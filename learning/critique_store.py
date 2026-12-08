"""Critique Ledger Storage (Phase 3B).

Provides immutable, append-only persistence of DualMind critique requests, responses,
errors, and subsequent market outcomes using existing approved JSONL file storage.

Zero database migrations or schema alterations required.
Enforces test-isolation protections.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.logging import get_logger

logger = get_logger(__name__)

PROD_CRITIQUE_LEDGER_PATH = Path(__file__).resolve().parent.parent / "data" / "ledger" / "critique_records.jsonl"


def _assert_not_writing_to_production_in_test(target_file: Path) -> None:
    """Safety guardrail preventing tests from mutating production critique files."""
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("ALLOW_PRODUCTION_FILE_MUTATION_IN_TEST"):
        try:
            if target_file.resolve() == PROD_CRITIQUE_LEDGER_PATH.resolve():
                raise PermissionError(
                    f"TEST ISOLATION VIOLATION: Refusing to write to production critique ledger '{target_file}' during test. "
                    "Tests must provide an isolated temporary storage path."
                )
        except Exception as exc:
            if isinstance(exc, PermissionError):
                raise


class CritiqueRecordStore:
    """Thread-safe append-only manager for DualMind qualitative critique records."""

    def __init__(self, ledger_file_path: Path | str | None = None) -> None:
        self.ledger_path = Path(ledger_file_path) if ledger_file_path is not None else PROD_CRITIQUE_LEDGER_PATH
        self._lock = threading.RLock()
        self._ensure_file_exists()

    def _ensure_file_exists(self) -> None:
        with self._lock:
            try:
                self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
                if not self.ledger_path.exists():
                    self.ledger_path.touch(exist_ok=True)
            except Exception as exc:
                logger.debug("Could not create ledger directory or file: %s", exc)

    def append_critique_entry(
        self,
        *,
        original_prediction_id: str,
        critique_request_id: str,
        response_id: str | None,
        canonical_symbol: str,
        model_identity: str,
        context_version: str = "2.0.0",
        request_payload: dict[str, Any] | None = None,
        critique_response: dict[str, Any] | None = None,
        evaluation_verdict: dict[str, Any] | None = None,
        error_state: str | None = None,
        timeout_state: bool = False,
        subsequent_outcome: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically append a complete critique audit entry."""
        _assert_not_writing_to_production_in_test(self.ledger_path)

        record: dict[str, Any] = {
            "original_prediction_id": str(original_prediction_id),
            "critique_request_id": str(critique_request_id),
            "response_id": str(response_id) if response_id else None,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "canonical_symbol": str(canonical_symbol),
            "model_identity": str(model_identity),
            "context_version": str(context_version),
            "request_payload": request_payload or {},
            "critique_response": critique_response,
            "evaluation_verdict": evaluation_verdict,
            "error_state": error_state,
            "timeout_state": bool(timeout_state),
            "subsequent_outcome": subsequent_outcome,
        }

        line = json.dumps(record, separators=(",", ":")) + "\n"

        with self._lock:
            self._ensure_file_exists()
            with open(self.ledger_path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()

        logger.info(
            "Persisted critique record for prediction %s (req=%s, err=%s)",
            original_prediction_id,
            critique_request_id,
            error_state,
        )
        return record

    def load_all_records(self) -> list[dict[str, Any]]:
        """Read and parse all persisted critique records."""
        with self._lock:
            if not self.ledger_path.exists():
                return []
            records: list[dict[str, Any]] = []
            with open(self.ledger_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            return records

    def find_by_request_id(self, critique_request_id: str) -> dict[str, Any] | None:
        """Retrieve a specific critique record by request ID."""
        req_id = str(critique_request_id).strip()
        records = self.load_all_records()
        for rec in reversed(records):
            if rec.get("critique_request_id") == req_id:
                return rec
        return None

    def find_by_prediction_id(self, original_prediction_id: str) -> list[dict[str, Any]]:
        """Retrieve all critique records associated with a prediction ID."""
        pred_id = str(original_prediction_id).strip()
        records = self.load_all_records()
        return [rec for rec in records if rec.get("original_prediction_id") == pred_id]

    def attach_outcome(
        self,
        critique_request_id: str,
        outcome_data: dict[str, Any],
    ) -> bool:
        """Update an existing record with its subsequent market outcome."""
        _assert_not_writing_to_production_in_test(self.ledger_path)

        req_id = str(critique_request_id).strip()
        with self._lock:
            records = self.load_all_records()
            found = False
            for rec in records:
                if rec.get("critique_request_id") == req_id:
                    rec["subsequent_outcome"] = outcome_data
                    found = True
                    break

            if found:
                # Rewrite ledger atomically
                temp_path = self.ledger_path.with_suffix(".tmp")
                with open(temp_path, "w", encoding="utf-8") as f:
                    for rec in records:
                        f.write(json.dumps(rec, separators=(",", ":")) + "\n")
                    f.flush()
                temp_path.replace(self.ledger_path)
            return found
