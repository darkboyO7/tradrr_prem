"""Quotex Historical Data Import and Storage Engine.

Adheres to Directive Section 2.2, 5.1, and 6:
- Provides the compliant, authorized file-based import pathway for user-provided CSV/JSON exports.
- Applies strict normalization and quality checks to every record.
- Maintains in-memory and persistent candle stores with sequence anomaly detection.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.logging import get_logger
from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_quotex_import_dir,
    resolve_storage_path,
)
from market_data.providers.quotex.exceptions import QuotexInvalidResponseError, QuotexSymbolUnsupportedError
from market_data.providers.quotex.models import QuotexCandle, QuotexDataStatus
from market_data.providers.quotex.normalizer import QuotexNormalizer
from market_data.providers.quotex.symbols import QuotexSymbolRegistry

logger = get_logger(__name__)

MAX_IMPORT_BYTES = 25 * 1024 * 1024  # 25 MB safety limit
MAX_IMPORT_ROWS = 100_000
_TIMEFRAME_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}


class QuotexDataImporter:
    """Institutional parser and storage repository for user-exported Quotex data."""

    def __init__(self, storage_dir: Path | str | None = None) -> None:
        self.storage_dir = resolve_storage_path(
            storage_dir,
            repo_default_path=PROD_DATA_DIR / "universe" / "quotex",
            priority_env_file_vars=("JARVIS_QUOTEX_IMPORT_DIR",),
            env_dir_resolver=get_quotex_import_dir,
        )
        assert_isolated_storage_write(self.storage_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._candles_dir = self.storage_dir / "candles"
        self._history_path = self.storage_dir / "import_history.jsonl"
        self._prediction_history_path = self.storage_dir / "analysis_prediction_history.jsonl"
        self._lock = threading.RLock()
        # In-memory store: (canonical_symbol, timeframe) -> sorted list of QuotexCandle
        self._store: dict[tuple[str, str], list[QuotexCandle]] = {}
        self._load_persisted_candles()

    @staticmethod
    def _validate_content_bounds(content: str) -> None:
        if not isinstance(content, str) or not content.strip():
            raise QuotexInvalidResponseError("Empty Quotex import content.")
        raw_bytes = len(content.encode("utf-8", errors="ignore"))
        if raw_bytes > MAX_IMPORT_BYTES:
            raise QuotexInvalidResponseError(
                f"Import payload size ({raw_bytes:,} bytes) exceeds limit ({MAX_IMPORT_BYTES:,} bytes)."
            )

    @staticmethod
    def _candle_filename(canonical_symbol: str, timeframe: str) -> str:
        safe_sym = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in canonical_symbol)
        safe_tf = "".join(ch if ch.isalnum() else "_" for ch in timeframe)
        return f"{safe_sym}__{safe_tf}.json"

    def _load_persisted_candles(self) -> None:
        if not self._candles_dir.exists():
            return
        for path in sorted(self._candles_dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                canon = str(raw.get("canonical_symbol", ""))
                tf = str(raw.get("timeframe", ""))
                rows = raw.get("candles", [])
                if not canon or not tf or not isinstance(rows, list):
                    continue
                loaded = [QuotexCandle.model_validate(item) for item in rows]
                loaded.sort(key=lambda c: c.timestamp_utc)
                self._store[(canon, tf)] = loaded
            except Exception as exc:
                logger.warning("Failed to load persisted Quotex candles", file=str(path), error=str(exc))

    def _persist_series(self, canonical_symbol: str, timeframe: str, candles: list[QuotexCandle]) -> None:
        assert_isolated_storage_write(self._candles_dir)
        self._candles_dir.mkdir(parents=True, exist_ok=True)
        target = self._candles_dir / self._candle_filename(canonical_symbol, timeframe)
        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        payload = {
            "canonical_symbol": canonical_symbol,
            "timeframe": timeframe,
            "updated_at_utc": datetime.now(UTC).isoformat(),
            "count": len(candles),
            "candles": [c.model_dump(mode="json") for c in candles],
        }
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    def _append_import_audit(self, record: dict[str, Any]) -> None:
        assert_isolated_storage_write(self._history_path)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        with self._history_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

    def record_analysis_prediction(self, record: dict[str, Any]) -> dict[str, Any]:
        """Persist read-only Quotex historical analysis/prediction record inside isolated store."""
        assert_isolated_storage_write(self._prediction_history_path)
        payload = dict(record)
        payload.setdefault("prediction_id", f"qx_pred_{uuid.uuid4().hex[:12]}")
        payload.setdefault("recorded_at_utc", datetime.now(UTC).isoformat())
        payload.setdefault("provenance", "IMPORTED_HISTORICAL")
        payload.setdefault("is_live_verified", False)
        payload.setdefault("execution_prohibited", True)
        with self._lock:
            self.storage_dir.mkdir(parents=True, exist_ok=True)
            with self._prediction_history_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
        return payload

    def get_analysis_prediction_history(
        self,
        symbol: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Read persisted read-only Quotex historical analysis/prediction records newest first."""
        if not self._prediction_history_path.exists():
            return []
        canon_filter: str | None = None
        if symbol:
            try:
                canon_filter = QuotexSymbolRegistry.resolve_symbol(symbol).canonical_symbol
            except Exception:
                canon_filter = symbol.strip().upper()
        records: list[dict[str, Any]] = []
        with self._lock:
            for line in self._prediction_history_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if canon_filter and rec.get("canonical_symbol") != canon_filter:
                    continue
                records.append(rec)
        records.reverse()
        return records[: max(1, limit)]

    def parse_csv_content(
        self,
        content: str,
        symbol: str,
        timeframe: str = "5m",
        provenance_id: str = "csv_import",
    ) -> list[QuotexCandle]:
        """Parse raw CSV text into validated QuotexCandle records."""
        self._validate_content_bounds(content)
        tf_clean = str(timeframe or "").strip().lower()
        if tf_clean not in QuotexNormalizer.VALID_TIMEFRAMES:
            raise QuotexInvalidResponseError(
                f"Unsupported timeframe '{timeframe}'. Allowed: {sorted(QuotexNormalizer.VALID_TIMEFRAMES)}."
            )
        mapping = QuotexSymbolRegistry.resolve_symbol(symbol)
        canonical_symbol = mapping.canonical_symbol

        reader = csv.DictReader(content.splitlines())
        if not reader.fieldnames:
            raise QuotexInvalidResponseError("Empty or invalid CSV file without headers.")

        # Normalize field names to lower
        field_map = {fn.strip().lower(): fn for fn in reader.fieldnames if fn}

        ts_col = next((field_map[k] for k in ("timestamp", "time", "datetime", "date") if k in field_map), None)
        open_col = next((field_map[k] for k in ("open", "o") if k in field_map), None)
        high_col = next((field_map[k] for k in ("high", "h") if k in field_map), None)
        low_col = next((field_map[k] for k in ("low", "l") if k in field_map), None)
        close_col = next((field_map[k] for k in ("close", "c") if k in field_map), None)
        vol_col = next((field_map[k] for k in ("volume", "vol", "v", "ticks") if k in field_map), None)
        payout_col = next((field_map[k] for k in ("payout", "profit", "return") if k in field_map), None)

        if not all((ts_col, open_col, high_col, low_col, close_col)):
            raise QuotexInvalidResponseError(
                f"CSV missing mandatory OHLC columns. Found: {reader.fieldnames}"
            )

        candles: list[QuotexCandle] = []
        for line_num, row in enumerate(reader, start=2):
            if len(candles) >= MAX_IMPORT_ROWS:
                raise QuotexInvalidResponseError(f"CSV exceeds maximum row limit ({MAX_IMPORT_ROWS}).")
            try:
                raw_ts = row[ts_col]
                o_val = float(row[open_col])
                h_val = float(row[high_col])
                l_val = float(row[low_col])
                c_val = float(row[close_col])
                vol_val = float(row[vol_col]) if vol_col and row.get(vol_col) not in (None, "") else 0.0
                payout_val = float(row[payout_col]) if payout_col and row.get(payout_col) not in (None, "") else None

                candle = QuotexNormalizer.validate_and_create_candle(
                    symbol=canonical_symbol,
                    timeframe=tf_clean,
                    raw_ts=raw_ts,
                    open_val=o_val,
                    high_val=h_val,
                    low_val=l_val,
                    close_val=c_val,
                    volume=vol_val,
                    payout=payout_val,
                    data_status=QuotexDataStatus.CACHED,
                    provenance_id=provenance_id,
                )
                candles.append(candle)
            except Exception as exc:
                logger.warning(
                    "Skipping invalid CSV line in Quotex import",
                    line=line_num,
                    error=str(exc),
                    symbol=canonical_symbol,
                )
                raise QuotexInvalidResponseError(f"Row {line_num} error: {exc}") from exc

        if not candles:
            raise QuotexInvalidResponseError("CSV contained headers but zero candle rows.")
        candles.sort(key=lambda c: c.timestamp_utc)
        return candles

    def parse_json_content(
        self,
        content: str,
        symbol: str,
        timeframe: str = "5m",
        provenance_id: str = "json_import",
    ) -> list[QuotexCandle]:
        """Parse raw JSON string (list of objects or dict) into validated QuotexCandle records."""
        self._validate_content_bounds(content)
        tf_clean = str(timeframe or "").strip().lower()
        if tf_clean not in QuotexNormalizer.VALID_TIMEFRAMES:
            raise QuotexInvalidResponseError(
                f"Unsupported timeframe '{timeframe}'. Allowed: {sorted(QuotexNormalizer.VALID_TIMEFRAMES)}."
            )
        mapping = QuotexSymbolRegistry.resolve_symbol(symbol)
        canonical_symbol = mapping.canonical_symbol

        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise QuotexInvalidResponseError(f"Malformed JSON content: {exc}") from exc

        raw_list: list[dict[str, Any]]
        if isinstance(data, list):
            raw_list = data
        elif isinstance(data, dict):
            if "candles" in data and isinstance(data["candles"], list):
                raw_list = data["candles"]
            elif "data" in data and isinstance(data["data"], list):
                raw_list = data["data"]
            else:
                raise QuotexInvalidResponseError("JSON object must contain 'candles' or 'data' list.")
        else:
            raise QuotexInvalidResponseError("JSON root must be a list or object.")

        if not raw_list:
            raise QuotexInvalidResponseError("JSON dataset contains zero candle records.")
        if len(raw_list) > MAX_IMPORT_ROWS:
            raise QuotexInvalidResponseError(f"JSON exceeds maximum row limit ({MAX_IMPORT_ROWS}).")

        candles: list[QuotexCandle] = []
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                raise QuotexInvalidResponseError(f"Item {idx} is not an object.")

            raw_ts = item.get("timestamp") or item.get("time") or item.get("datetime")
            if raw_ts is None:
                raise QuotexInvalidResponseError(f"Item {idx} missing timestamp.")

            try:
                o_val = float(item["open"])
                h_val = float(item["high"])
                l_val = float(item["low"])
                c_val = float(item["close"])
                vol_val = float(item.get("volume", 0.0) or 0.0)
                payout_val = float(item["payout"]) if item.get("payout") is not None else None

                candle = QuotexNormalizer.validate_and_create_candle(
                    symbol=canonical_symbol,
                    timeframe=tf_clean,
                    raw_ts=raw_ts,
                    open_val=o_val,
                    high_val=h_val,
                    low_val=l_val,
                    close_val=c_val,
                    volume=vol_val,
                    payout=payout_val,
                    data_status=QuotexDataStatus.CACHED,
                    provenance_id=provenance_id,
                )
                candles.append(candle)
            except Exception as exc:
                raise QuotexInvalidResponseError(f"Item {idx} error: {exc}") from exc

        candles.sort(key=lambda c: c.timestamp_utc)
        return candles

    def register_candles(
        self,
        symbol: str,
        timeframe: str,
        candles: list[QuotexCandle],
        persist: bool = True,
    ) -> int:
        """Register candles into persistent repository, replacing/merging duplicates cleanly."""
        mapping = QuotexSymbolRegistry.resolve_symbol(symbol)
        tf_clean = str(timeframe or "5m").strip().lower()
        key = (mapping.canonical_symbol, tf_clean)

        with self._lock:
            existing = self._store.get(key, [])
            merged_map: dict[datetime, QuotexCandle] = {c.timestamp_utc: c for c in existing}
            for c in candles:
                merged_map[c.timestamp_utc] = c

            sorted_candles = sorted(merged_map.values(), key=lambda c: c.timestamp_utc)
            self._store[key] = sorted_candles
            if persist:
                self._persist_series(mapping.canonical_symbol, tf_clean, sorted_candles)
            logger.info(
                "Registered Quotex imported candles",
                symbol=mapping.canonical_symbol,
                timeframe=tf_clean,
                count=len(sorted_candles),
                added=len(candles),
            )
            return len(sorted_candles)

    def import_content_audited(
        self,
        content: str,
        fmt: str,
        symbol: str,
        timeframe: str = "5m",
        filename: str = "<memory>",
        skip_invalid_rows: bool = True,
    ) -> dict[str, Any]:
        """Validate, audit (duplicates/gaps/ordering/row errors), persist, and register imported data."""
        import_id = f"qx_imp_{uuid.uuid4().hex[:10]}"
        now_iso = datetime.now(UTC).isoformat()
        fmt_clean = str(fmt or "csv").strip().lower()
        tf_clean = str(timeframe or "5m").strip().lower()
        content_sha = hashlib.sha256(content.encode("utf-8", errors="ignore")).hexdigest()[:16]

        try:
            mapping = QuotexSymbolRegistry.resolve_symbol(symbol)
            canon = mapping.canonical_symbol
        except QuotexSymbolUnsupportedError as exc:
            rec = {
                "import_id": import_id,
                "timestamp_utc": now_iso,
                "filename": Path(filename).name if filename else "<memory>",
                "file_sha256": content_sha,
                "symbol": symbol,
                "canonical_symbol": symbol,
                "timeframe": tf_clean,
                "status": "FAILED",
                "imported_count": 0,
                "total_stored": 0,
                "row_count": 0,
                "error_count": 1,
                "errors": [str(exc)],
                "duplicate_count": 0,
                "gap_count": 0,
                "out_of_order_count": 0,
                "has_volume": False,
                "timezone": "UTC",
            }
            self._append_import_audit(rec)
            raise

        row_errors: list[str] = []
        raw_candles: list[QuotexCandle] = []
        total_rows = 0

        try:
            self._validate_content_bounds(content)
            if tf_clean not in QuotexNormalizer.VALID_TIMEFRAMES:
                raise QuotexInvalidResponseError(
                    f"Unsupported timeframe '{timeframe}'. Allowed: {sorted(QuotexNormalizer.VALID_TIMEFRAMES)}."
                )

            if fmt_clean == "json":
                try:
                    data = json.loads(content)
                except json.JSONDecodeError as exc:
                    raise QuotexInvalidResponseError(f"Malformed JSON content: {exc}") from exc
                if isinstance(data, list):
                    rows = data
                elif isinstance(data, dict) and isinstance(data.get("candles") or data.get("data"), list):
                    rows = data.get("candles") or data.get("data")
                else:
                    raise QuotexInvalidResponseError("JSON must be a list or object containing 'candles' / 'data'.")
                total_rows = len(rows)
                if total_rows == 0:
                    raise QuotexInvalidResponseError("JSON contains zero rows.")
                if total_rows > MAX_IMPORT_ROWS:
                    raise QuotexInvalidResponseError(f"Row count {total_rows} exceeds {MAX_IMPORT_ROWS}.")
                for idx, item in enumerate(rows):
                    if not isinstance(item, dict):
                        msg = f"Row {idx + 1}: Item is not a JSON object"
                        if not skip_invalid_rows:
                            raise QuotexInvalidResponseError(msg)
                        row_errors.append(msg)
                        continue
                    raw_ts = item.get("timestamp") or item.get("time") or item.get("datetime")
                    if raw_ts is None:
                        msg = f"Row {idx + 1}: Missing timestamp"
                        if not skip_invalid_rows:
                            raise QuotexInvalidResponseError(msg)
                        row_errors.append(msg)
                        continue
                    try:
                        c = QuotexNormalizer.validate_and_create_candle(
                            symbol=canon,
                            timeframe=tf_clean,
                            raw_ts=raw_ts,
                            open_val=float(item["open"]),
                            high_val=float(item["high"]),
                            low_val=float(item["low"]),
                            close_val=float(item["close"]),
                            volume=float(item.get("volume", 0.0) or 0.0),
                            payout=float(item["payout"]) if item.get("payout") is not None else None,
                            data_status=QuotexDataStatus.CACHED,
                            provenance_id=import_id,
                        )
                        raw_candles.append(c)
                    except Exception as exc:
                        msg = f"Row {idx + 1}: {exc}"
                        if not skip_invalid_rows:
                            raise QuotexInvalidResponseError(msg) from exc
                        row_errors.append(msg)
            else:
                reader = csv.DictReader(content.splitlines())
                if not reader.fieldnames:
                    raise QuotexInvalidResponseError("Empty or invalid CSV file without headers.")
                field_map = {fn.strip().lower(): fn for fn in reader.fieldnames if fn}
                ts_col = next((field_map[k] for k in ("timestamp", "time", "datetime", "date") if k in field_map), None)
                open_col = next((field_map[k] for k in ("open", "o") if k in field_map), None)
                high_col = next((field_map[k] for k in ("high", "h") if k in field_map), None)
                low_col = next((field_map[k] for k in ("low", "l") if k in field_map), None)
                close_col = next((field_map[k] for k in ("close", "c") if k in field_map), None)
                vol_col = next((field_map[k] for k in ("volume", "vol", "v", "ticks") if k in field_map), None)
                payout_col = next((field_map[k] for k in ("payout", "profit", "return") if k in field_map), None)
                if not all((ts_col, open_col, high_col, low_col, close_col)):
                    raise QuotexInvalidResponseError(f"CSV missing mandatory OHLC columns. Found: {reader.fieldnames}")
                for line_num, row in enumerate(reader, start=2):
                    total_rows += 1
                    if total_rows > MAX_IMPORT_ROWS:
                        raise QuotexInvalidResponseError(f"Row count exceeds {MAX_IMPORT_ROWS}.")
                    try:
                        c = QuotexNormalizer.validate_and_create_candle(
                            symbol=canon,
                            timeframe=tf_clean,
                            raw_ts=row[ts_col],
                            open_val=float(row[open_col]),
                            high_val=float(row[high_col]),
                            low_val=float(row[low_col]),
                            close_val=float(row[close_col]),
                            volume=float(row[vol_col]) if vol_col and row.get(vol_col) not in (None, "") else 0.0,
                            payout=float(row[payout_col]) if payout_col and row.get(payout_col) not in (None, "") else None,
                            data_status=QuotexDataStatus.CACHED,
                            provenance_id=import_id,
                        )
                        raw_candles.append(c)
                    except Exception as exc:
                        msg = f"Line {line_num}: {exc}"
                        if not skip_invalid_rows:
                            raise QuotexInvalidResponseError(msg) from exc
                        row_errors.append(msg)

            if not raw_candles:
                raise QuotexInvalidResponseError(
                    f"No valid candles imported ({len(row_errors)} row errors)."
                )

            exp_sec = _TIMEFRAME_SECONDS.get(tf_clean, 300)
            seq_audit = QuotexNormalizer.validate_series_sequence(raw_candles, expected_interval_seconds=exp_sec)
            sorted_candles = sorted(raw_candles, key=lambda c: c.timestamp_utc)
            total_stored = self.register_candles(canon, tf_clean, sorted_candles, persist=True)
            sorted_stored = self.get_candles(canon, tf_clean)
            stored_seq = QuotexNormalizer.validate_series_sequence(sorted_stored, expected_interval_seconds=exp_sec)
            has_vol = any(c.volume > 0 for c in sorted_candles)
            record = {
                "import_id": import_id,
                "timestamp_utc": now_iso,
                "filename": Path(filename).name if filename else "<memory>",
                "file_sha256": content_sha,
                "symbol": symbol,
                "canonical_symbol": canon,
                "timeframe": tf_clean,
                "status": "PARTIAL" if row_errors else "SUCCESS",
                "row_count": total_rows,
                "imported_count": len(raw_candles),
                "total_stored": total_stored,
                "error_count": len(row_errors),
                "errors": row_errors[:25],
                "duplicate_count": seq_audit["duplicate_count"],
                "out_of_order_count": seq_audit["out_of_order_count"],
                "gap_count": stored_seq["gap_count"],
                "gaps": stored_seq["gaps"][:25],
                "has_volume": has_vol,
                "timezone": "UTC",
                "min_ts": sorted_stored[0].timestamp_utc.isoformat() if sorted_stored else None,
                "max_ts": sorted_stored[-1].timestamp_utc.isoformat() if sorted_stored else None,
                "last_close": sorted_stored[-1].close if sorted_stored else 0.0,
            }
            self._append_import_audit(record)
            return record
        except Exception as exc:
            err_msg = str(exc)
            failed_rec = {
                "import_id": import_id,
                "timestamp_utc": now_iso,
                "filename": Path(filename).name if filename else "<memory>",
                "file_sha256": content_sha,
                "symbol": symbol,
                "canonical_symbol": canon,
                "timeframe": tf_clean,
                "status": "FAILED",
                "row_count": total_rows,
                "imported_count": 0,
                "total_stored": len(self.get_candles(canon, tf_clean)),
                "error_count": len(row_errors) + 1,
                "errors": (row_errors[:20] + [err_msg]) if row_errors else [err_msg],
                "duplicate_count": 0,
                "out_of_order_count": 0,
                "gap_count": 0,
                "gaps": [],
                "has_volume": False,
                "timezone": "UTC",
            }
            self._append_import_audit(failed_rec)
            raise QuotexInvalidResponseError(err_msg) from exc

    def import_file(
        self,
        file_path: Path | str,
        symbol: str,
        timeframe: str = "5m",
        skip_invalid_rows: bool = True,
    ) -> dict[str, Any]:
        """Load, validate, and persist a local CSV or JSON Quotex candle export."""
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            raise QuotexInvalidResponseError(f"Import file not found: {p}")
        sz = p.stat().st_size
        if sz <= 0:
            raise QuotexInvalidResponseError(f"Import file is empty: {p.name}")
        if sz > MAX_IMPORT_BYTES:
            raise QuotexInvalidResponseError(f"Import file exceeds 25 MB limit ({sz:,} bytes).")
        content = p.read_text(encoding="utf-8-sig")
        fmt = "json" if p.suffix.lower() == ".json" else "csv"
        return self.import_content_audited(
            content=content,
            fmt=fmt,
            symbol=symbol,
            timeframe=timeframe,
            filename=p.name,
            skip_invalid_rows=skip_invalid_rows,
        )

    def get_import_history(self, symbol: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Read persisted import audit history sorted newest first."""
        if not self._history_path.exists():
            return []
        canon_filter: str | None = None
        if symbol:
            try:
                canon_filter = QuotexSymbolRegistry.resolve_symbol(symbol).canonical_symbol
            except Exception:
                canon_filter = symbol.strip().upper()
        records: list[dict[str, Any]] = []
        for line in self._history_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if canon_filter and rec.get("canonical_symbol") != canon_filter:
                continue
            records.append(rec)
        records.reverse()
        return records[: max(1, limit)]

    def list_imported_series(self) -> list[dict[str, Any]]:
        """Return metadata for every (symbol, timeframe) series held in the imported store."""
        out: list[dict[str, Any]] = []
        with self._lock:
            for (canon, tf), candles in sorted(self._store.items()):
                if not candles:
                    continue
                exp_sec = _TIMEFRAME_SECONDS.get(tf, 300)
                seq = QuotexNormalizer.validate_series_sequence(candles, expected_interval_seconds=exp_sec)
                out.append({
                    "canonical_symbol": canon,
                    "timeframe": tf,
                    "bar_count": len(candles),
                    "min_timestamp_utc": candles[0].timestamp_utc.isoformat(),
                    "max_timestamp_utc": candles[-1].timestamp_utc.isoformat(),
                    "last_close": candles[-1].close,
                    "has_volume": any(c.volume > 0 for c in candles),
                    "gap_count": seq["gap_count"],
                    "source_provider": candles[-1].source_provider,
                })
        return out

    def get_candles(
        self,
        symbol: str,
        timeframe: str = "5m",
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int | None = None,
    ) -> list[QuotexCandle]:
        """Query candles from repository with optional time-range and limit filters."""
        mapping = QuotexSymbolRegistry.resolve_symbol(symbol)
        key = (mapping.canonical_symbol, str(timeframe or "5m").strip().lower())
        with self._lock:
            candles = list(self._store.get(key, []))

        if not candles:
            return []

        filtered = candles
        if start_time is not None:
            st = start_time.astimezone(UTC) if start_time.tzinfo else start_time.replace(tzinfo=UTC)
            filtered = [c for c in filtered if c.timestamp_utc >= st]

        if end_time is not None:
            et = end_time.astimezone(UTC) if end_time.tzinfo else end_time.replace(tzinfo=UTC)
            filtered = [c for c in filtered if c.timestamp_utc <= et]

        if limit is not None and limit > 0:
            filtered = filtered[-limit:]

        return list(filtered)

    def clear(self, clear_disk: bool = False) -> None:
        """Clear in-memory loaded data (and optionally persisted disk files)."""
        with self._lock:
            self._store.clear()
            if clear_disk and self._candles_dir.exists():
                for p in self._candles_dir.glob("*.json"):
                    try:
                        p.unlink()
                    except Exception:
                        pass
