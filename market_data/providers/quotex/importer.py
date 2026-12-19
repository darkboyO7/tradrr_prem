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
import re
import statistics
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
from market_data.providers.quotex.exceptions import (
    QuotexClarificationRequiredError,
    QuotexInvalidResponseError,
    QuotexSymbolUnsupportedError,
)
from market_data.providers.quotex.models import QuotexCandle, QuotexDataStatus, QuotexSymbolMapping
from market_data.providers.quotex.normalizer import QuotexNormalizer
from market_data.providers.quotex.symbols import QuotexSymbolRegistry

logger = get_logger(__name__)

MAX_IMPORT_BYTES = 50 * 1024 * 1024  # 50 MB safety limit for large historical exports
MAX_IMPORT_ROWS = 250_000
_TIMEFRAME_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}
_SECONDS_TO_TIMEFRAME: dict[int, str] = {v: k for k, v in _TIMEFRAME_SECONDS.items()}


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
        self._raw_archive_dir = self.storage_dir / "raw_archive"
        self._history_path = self.storage_dir / "import_history.jsonl"
        self._prediction_history_path = self.storage_dir / "analysis_prediction_history.jsonl"
        self._lock = threading.RLock()
        # In-memory store: (canonical_symbol, timeframe) -> sorted list of QuotexCandle
        self._store: dict[tuple[str, str], list[QuotexCandle]] = {}
        self._load_persisted_candles()

    def _archive_raw_import(self, import_id: str, sha16: str, fmt: str, content: str) -> str:
        """Preserve original imported raw export bytes cleanly inside isolated raw_archive."""
        assert_isolated_storage_write(self._raw_archive_dir)
        self._raw_archive_dir.mkdir(parents=True, exist_ok=True)
        ext = "json" if str(fmt).lower() == "json" else "csv"
        dest = self._raw_archive_dir / f"{import_id}_{sha16}.{ext}"
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, dest)
        return str(dest)

    @staticmethod
    def resolve_symbol_flexible(raw_symbol: str | None) -> QuotexSymbolMapping | None:
        """Resolve common export symbol notations strictly preserving OTC vs NON_OTC identity."""
        s = str(raw_symbol or "").strip().upper()
        if not s:
            return None
        direct = QuotexSymbolRegistry.get_mapping(s)
        if direct is not None:
            return direct

        # Normalize separators without dropping (OTC) or _QX tags
        has_otc = ("OTC" in s)
        has_qx = ("_QX" in s or " QX" in s or "QUOTEX" in s.replace("QUOTEX:", ""))
        core = re.sub(r"^QUOTEX:", "", s)
        core = re.sub(r"\(?\bOTC\b\)?", "", core)
        core = re.sub(r"\(?\bQX\b\)?", "", core)
        core = re.sub(r"[^A-Z0-9]", "", core)
        if not core:
            return None

        candidates: list[str] = []
        if has_otc:
            candidates.append(f"QUOTEX:{core}_OTC")
        elif has_qx:
            candidates.append(f"QUOTEX:{core}_QX")
        else:
            candidates.append(f"QUOTEX:{core}")
            # Never auto-guess SPOT -> OTC!
        for cand in candidates:
            m = QuotexSymbolRegistry.get_mapping(cand)
            if m is not None:
                return m
        return None

    @classmethod
    def _sniff_csv_delimiter(cls, content: str) -> str:
        lines = [ln for ln in content.splitlines() if ln.strip()]
        if not lines:
            return ","
        hdr = lines[0]
        for cand_d in (";", "\t", "|", ","):
            if hdr.count(cand_d) >= 4:
                return cand_d
        try:
            dialect = csv.Sniffer().sniff("\n".join(lines[:5]), delimiters=",;\t|")
            return str(dialect.delimiter)
        except Exception:
            return ","

    @classmethod
    def inspect_export_metadata(
        cls,
        content: str,
        fmt: str,
        *,
        filename: str | None = None,
        symbol: str | None = None,
        timeframe: str | None = None,
        source_timezone: str | None = None,
    ) -> dict[str, Any]:
        """Auto-detect instrument, timeframe, fields & timezone status, requesting clarification if ambiguous."""
        fmt_clean = str(fmt or "csv").strip().lower()
        sym_candidates: list[str] = []
        tf_hints: list[str] = []
        available_fields: list[str] = []
        delim = ","
        split_date_time = False
        naive_sample_count = 0
        sample_dts: list[datetime] = []

        fn_str = str(filename or "").strip()
        if fn_str:
            stem_u = Path(fn_str).stem.upper()
            # Match instrument from filename tokens (e.g. EURUSD_OTC, BTCUSD_QX, EURUSD)
            for m in QuotexSymbolRegistry.get_all_mappings():
                tok = m.provider_symbol.upper()
                if re.search(rf"(?:^|[^A-Z0-9]){re.escape(tok)}(?:$|[^A-Z0-9])", stem_u):
                    if m.canonical_symbol not in sym_candidates:
                        sym_candidates.append(m.canonical_symbol)
            # Filter substring overlap: if both EURUSD_OTC and EURUSD match (rare due to regex), keep OTC only if _OTC matches
            if any(c.endswith("_OTC") for c in sym_candidates) and "OTC" in stem_u:
                sym_candidates = [c for c in sym_candidates if c.endswith("_OTC") or c.endswith("_QX")]
            for tf_tag in ("1M", "5M", "15M", "30M", "1H", "4H", "1D", "M1", "M5", "M15", "M30", "H1", "H4", "D1"):
                if re.search(rf"(?:^|[^A-Z0-9]){tf_tag}(?:$|[^A-Z0-9])", stem_u):
                    norm_tf = {"M1": "1m", "M5": "5m", "M15": "15m", "M30": "30m", "H1": "1h", "H4": "4h", "D1": "1d"}.get(tf_tag, tf_tag.lower())
                    if norm_tf not in tf_hints:
                        tf_hints.append(norm_tf)

        raw_rows: list[dict[str, Any]] = []
        if fmt_clean == "json":
            try:
                data = json.loads(content)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                for sk in ("canonical_symbol", "symbol", "instrument", "asset", "pair", "ticker"):
                    if data.get(sk):
                        resolved = cls.resolve_symbol_flexible(str(data[sk]))
                        if resolved and resolved.canonical_symbol not in sym_candidates:
                            sym_candidates.append(resolved.canonical_symbol)
                for tk in ("timeframe", "interval", "period", "tf"):
                    if data.get(tk):
                        t_l = str(data[tk]).strip().lower()
                        if t_l in _TIMEFRAME_SECONDS and t_l not in tf_hints:
                            tf_hints.append(t_l)
                for jkey in ("candles", "data", "history", "bars", "ohlc", "records"):
                    if isinstance(data.get(jkey), list):
                        raw_rows = [r for r in data[jkey][:80] if isinstance(r, dict)]
                        break
            elif isinstance(data, list):
                raw_rows = [r for r in data[:80] if isinstance(r, dict)]
            if raw_rows:
                available_fields = sorted({str(k).strip().lower() for r in raw_rows[:10] for k in r.keys()})
        else:
            lines = [ln for ln in content.splitlines() if ln.strip()]
            delim = cls._sniff_csv_delimiter(content)
            if lines:
                reader = csv.DictReader(lines[:85], delimiter=delim)
                if reader.fieldnames:
                    available_fields = [fn.strip().lower() for fn in reader.fieldnames if fn]
                    raw_rows = [dict(r) for r in reader]

        field_set = set(available_fields)
        if ("date" in field_set and "time" in field_set) and not any(k in field_set for k in ("timestamp", "datetime", "ts", "t")):
            split_date_time = True

        row_syms: list[str] = []
        row_tfs: list[str] = []
        for r in raw_rows[:80]:
            rl = {str(k).strip().lower(): v for k, v in r.items()}
            for sk in ("canonical_symbol", "symbol", "instrument", "asset", "pair", "ticker"):
                if rl.get(sk):
                    m = cls.resolve_symbol_flexible(str(rl[sk]))
                    if m and m.canonical_symbol not in row_syms:
                        row_syms.append(m.canonical_symbol)
            for tk in ("timeframe", "interval", "period", "tf"):
                if rl.get(tk):
                    tl = str(rl[tk]).strip().lower()
                    if tl in _TIMEFRAME_SECONDS and tl not in row_tfs:
                        row_tfs.append(tl)
            raw_ts = (
                f"{rl['date']} {rl['time']}"
                if split_date_time and rl.get("date") and rl.get("time")
                else next((rl[k] for k in ("timestamp", "datetime", "time", "date", "ts", "t", "open_time") if rl.get(k) not in (None, "")), None)
            )
            if raw_ts is not None:
                try:
                    dt_u, _, was_naive = QuotexNormalizer.parse_timestamp_detailed(raw_ts, default_tz=source_timezone)
                    sample_dts.append(dt_u)
                    if was_naive and not source_timezone:
                        naive_sample_count += 1
                except Exception:
                    pass

        if row_syms:
            sym_candidates = row_syms
        if row_tfs:
            tf_hints = row_tfs

        inferred_interval_sec: int | None = None
        if len(sample_dts) >= 3:
            sample_sorted = sorted(set(sample_dts))
            deltas = [
                int(round((sample_sorted[i] - sample_sorted[i - 1]).total_seconds()))
                for i in range(1, len(sample_sorted))
                if (sample_sorted[i] - sample_sorted[i - 1]).total_seconds() > 0
            ]
            if deltas:
                inferred_interval_sec = int(statistics.median(deltas))
                if not tf_hints and inferred_interval_sec in _SECONDS_TO_TIMEFRAME:
                    tf_hints.append(_SECONDS_TO_TIMEFRAME[inferred_interval_sec])

        resolved_explicit_sym = cls.resolve_symbol_flexible(symbol) if symbol else None
        inferred_sym = (
            resolved_explicit_sym.canonical_symbol
            if resolved_explicit_sym
            else (sym_candidates[0] if len(sym_candidates) == 1 else None)
        )
        explicit_tf = str(timeframe).strip().lower() if timeframe else None
        inferred_tf = explicit_tf if explicit_tf in _TIMEFRAME_SECONDS else (tf_hints[0] if len(tf_hints) == 1 else None)

        missing_fields: list[str] = []
        clarification_reasons: list[str] = []
        if not symbol and inferred_sym is None:
            missing_fields.append("symbol")
            if len(sym_candidates) > 1:
                clarification_reasons.append(f"Multiple symbols detected ({sym_candidates}); specify target or use multi-instrument import.")
            else:
                clarification_reasons.append("Instrument symbol could not be reliably identified from file contents or filename.")
        if not timeframe and inferred_tf is None:
            missing_fields.append("timeframe")
            clarification_reasons.append(
                f"Timeframe could not be reliably identified (median delta={inferred_interval_sec}s; hints={tf_hints})."
            )

        return {
            "delimiter": delim,
            "available_fields": available_fields,
            "has_volume": any(k in field_set for k in ("volume", "vol", "v", "ticks")),
            "has_payout": any(k in field_set for k in ("payout", "profit", "return")),
            "split_date_time": split_date_time,
            "detected_symbols": sym_candidates,
            "inferred_symbol": inferred_sym,
            "tf_hints": tf_hints,
            "inferred_timeframe": inferred_tf,
            "inferred_interval_seconds": inferred_interval_sec,
            "timezone_assumed_utc": naive_sample_count > 0,
            "naive_sample_count": naive_sample_count,
            "needs_clarification": bool(missing_fields),
            "missing_fields": missing_fields,
            "clarification_message": " ".join(clarification_reasons),
        }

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
        symbol: str | None = None,
        timeframe: str | None = None,
        filename: str = "<memory>",
        skip_invalid_rows: bool = True,
        source_path: str | None = None,
        source_origin: str | None = None,
        source_timezone: str | None = None,
        source_evidence: str | None = None,
    ) -> dict[str, Any]:
        """Validate, audit, archive original payload, quarantine corrupt rows, and register candles."""
        import_id = f"qx_imp_{uuid.uuid4().hex[:10]}"
        now_iso = datetime.now(UTC).isoformat()
        fmt_clean = str(fmt or "csv").strip().lower()
        content_sha = hashlib.sha256(content.encode("utf-8", errors="ignore")).hexdigest()[:16]
        origin_clean = str(source_origin or "IN_MEMORY_CONTENT").strip().upper()
        src_path_clean = str(source_path or "").strip()
        evidence_clean = str(source_evidence or "").strip()

        meta = self.inspect_export_metadata(
            content,
            fmt_clean,
            filename=filename,
            symbol=symbol,
            timeframe=timeframe,
            source_timezone=source_timezone,
        )
        if meta["needs_clarification"]:
            raise QuotexClarificationRequiredError(meta["clarification_message"], clarification=meta)

        eff_symbol = symbol or str(meta["inferred_symbol"] or "")
        tf_clean = str(timeframe or meta["inferred_timeframe"] or "5m").strip().lower()

        try:
            mapping = self.resolve_symbol_flexible(eff_symbol) or QuotexSymbolRegistry.resolve_symbol(eff_symbol)
            canon = mapping.canonical_symbol
        except QuotexSymbolUnsupportedError as exc:
            rec = {
                "import_id": import_id,
                "timestamp_utc": now_iso,
                "filename": Path(filename).name if filename else "<memory>",
                "source_path": src_path_clean,
                "source_origin": origin_clean,
                "source_evidence": evidence_clean,
                "file_sha256": content_sha,
                "symbol": eff_symbol,
                "canonical_symbol": eff_symbol,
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
        raw_quarantine_items: list[dict[str, Any]] = []
        timezone_warnings: list[str] = []
        raw_candles: list[QuotexCandle] = []
        total_rows = 0
        naive_ts_rows = 0

        try:
            self._validate_content_bounds(content)
            if tf_clean not in QuotexNormalizer.VALID_TIMEFRAMES:
                raise QuotexInvalidResponseError(
                    f"Unsupported timeframe '{tf_clean}'. Allowed: {sorted(QuotexNormalizer.VALID_TIMEFRAMES)}."
                )

            raw_archive_path = self._archive_raw_import(import_id, content_sha, fmt_clean, content)

            if fmt_clean == "json":
                try:
                    data = json.loads(content)
                except json.JSONDecodeError as exc:
                    raise QuotexInvalidResponseError(f"Malformed JSON content: {exc}") from exc
                if isinstance(data, list):
                    rows = data
                elif isinstance(data, dict):
                    rows = None
                    for jkey in ("candles", "data", "history", "bars", "ohlc", "records"):
                        if isinstance(data.get(jkey), list):
                            rows = data.get(jkey)
                            break
                    if rows is None:
                        raise QuotexInvalidResponseError("JSON must be a list or object containing 'candles'/'data'/'history'/'bars'.")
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
                        raw_quarantine_items.append({
                            "line": idx + 1,
                            "category": "RAW_PARSE_ERROR",
                            "severity": "HIGH",
                            "reason": msg,
                            "original_record": str(item)[:200],
                            "preserved_not_deleted": True,
                        })
                        continue
                    item_l = {str(k).strip().lower(): v for k, v in item.items()}
                    raw_ts = (
                        f"{item_l['date']} {item_l['time']}"
                        if item_l.get("date") and item_l.get("time") and not any(k in item_l for k in ("timestamp", "datetime", "ts", "t"))
                        else next((item_l[k] for k in ("timestamp", "time", "datetime", "date", "t", "ts", "open_time") if item_l.get(k) not in (None, "")), None)
                    )
                    if raw_ts is None:
                        msg = f"Row {idx + 1}: Missing timestamp"
                        if not skip_invalid_rows:
                            raise QuotexInvalidResponseError(msg)
                        row_errors.append(msg)
                        raw_quarantine_items.append({
                            "line": idx + 1,
                            "category": "MISSING_TIMESTAMP",
                            "severity": "HIGH",
                            "reason": msg,
                            "original_record": item,
                            "preserved_not_deleted": True,
                        })
                        continue
                    try:
                        _, _, was_naive = QuotexNormalizer.parse_timestamp_detailed(raw_ts, default_tz=source_timezone)
                        if was_naive and not source_timezone:
                            naive_ts_rows += 1
                        o_val = item_l.get("open", item_l.get("o"))
                        h_val = item_l.get("high", item_l.get("h"))
                        l_val = item_l.get("low", item_l.get("l"))
                        c_val = item_l.get("close", item_l.get("c"))
                        v_val = item_l.get("volume", item_l.get("vol", item_l.get("v", 0.0)))
                        p_val = item_l.get("payout", item_l.get("profit"))
                        c = QuotexNormalizer.validate_and_create_candle(
                            symbol=canon,
                            timeframe=tf_clean,
                            raw_ts=raw_ts,
                            open_val=float(o_val),
                            high_val=float(h_val),
                            low_val=float(l_val),
                            close_val=float(c_val),
                            volume=float(v_val or 0.0),
                            payout=float(p_val) if p_val is not None else None,
                            data_status=QuotexDataStatus.CACHED,
                            provenance_id=import_id,
                            default_tz=source_timezone,
                        )
                        raw_candles.append(c)
                    except Exception as exc:
                        msg = f"Row {idx + 1}: {exc}"
                        if not skip_invalid_rows:
                            raise QuotexInvalidResponseError(msg) from exc
                        row_errors.append(msg)
                        raw_quarantine_items.append({
                            "line": idx + 1,
                            "category": "ROW_VALIDATION_ERROR",
                            "severity": "HIGH",
                            "reason": str(exc),
                            "original_record": item,
                            "preserved_not_deleted": True,
                        })
            else:
                lines = [ln for ln in content.splitlines() if ln.strip()]
                delim = str(meta.get("delimiter") or self._sniff_csv_delimiter(content))
                reader = csv.DictReader(lines, delimiter=delim)
                if not reader.fieldnames:
                    raise QuotexInvalidResponseError("Empty or invalid CSV file without headers.")
                field_map = {fn.strip().lower(): fn for fn in reader.fieldnames if fn}
                has_split_dt = bool(meta.get("split_date_time")) and ("date" in field_map and "time" in field_map)
                ts_col = next((field_map[k] for k in ("timestamp", "datetime", "time", "date", "ts", "t", "open_time") if k in field_map), None)
                open_col = next((field_map[k] for k in ("open", "o") if k in field_map), None)
                high_col = next((field_map[k] for k in ("high", "h") if k in field_map), None)
                low_col = next((field_map[k] for k in ("low", "l") if k in field_map), None)
                close_col = next((field_map[k] for k in ("close", "c") if k in field_map), None)
                vol_col = next((field_map[k] for k in ("volume", "vol", "v", "ticks") if k in field_map), None)
                payout_col = next((field_map[k] for k in ("payout", "profit", "return") if k in field_map), None)
                if not all((ts_col or has_split_dt, open_col, high_col, low_col, close_col)):
                    raise QuotexInvalidResponseError(f"CSV missing mandatory OHLC columns. Found: {reader.fieldnames}")
                for line_num, row in enumerate(reader, start=2):
                    total_rows += 1
                    if total_rows > MAX_IMPORT_ROWS:
                        raise QuotexInvalidResponseError(f"Row count exceeds {MAX_IMPORT_ROWS}.")
                    try:
                        raw_ts_val = (
                            f"{row[field_map['date']]} {row[field_map['time']]}"
                            if has_split_dt
                            else row[ts_col]  # type: ignore[index]
                        )
                        _, _, was_naive = QuotexNormalizer.parse_timestamp_detailed(raw_ts_val, default_tz=source_timezone)
                        if was_naive and not source_timezone:
                            naive_ts_rows += 1
                        c = QuotexNormalizer.validate_and_create_candle(
                            symbol=canon,
                            timeframe=tf_clean,
                            raw_ts=raw_ts_val,
                            open_val=float(row[open_col]),
                            high_val=float(row[high_col]),
                            low_val=float(row[low_col]),
                            close_val=float(row[close_col]),
                            volume=float(row[vol_col]) if vol_col and row.get(vol_col) not in (None, "") else 0.0,
                            payout=float(row[payout_col]) if payout_col and row.get(payout_col) not in (None, "") else None,
                            data_status=QuotexDataStatus.CACHED,
                            provenance_id=import_id,
                            default_tz=source_timezone,
                        )
                        raw_candles.append(c)
                    except Exception as exc:
                        msg = f"Line {line_num}: {exc}"
                        if not skip_invalid_rows:
                            raise QuotexInvalidResponseError(msg) from exc
                        row_errors.append(msg)
                        raw_quarantine_items.append({
                            "line": line_num,
                            "category": "ROW_VALIDATION_ERROR",
                            "severity": "HIGH",
                            "reason": str(exc),
                            "original_record": dict(row),
                            "preserved_not_deleted": True,
                        })

            if naive_ts_rows > 0:
                timezone_warnings.append(f"{naive_ts_rows} timestamp(s) lacked timezone offset and were normalized as UTC (pass source_timezone if non-UTC).")

            if not raw_candles:
                from intelligence.quotex.quotex_data_quality import QuotexDataQualityEngine

                QuotexDataQualityEngine(storage_dir=self.storage_dir).assess_candles(
                    [],
                    canonical_symbol=canon,
                    timeframe=tf_clean,
                    raw_quarantine_items=raw_quarantine_items,
                    timezone_warnings=timezone_warnings,
                    persist_quarantine=True,
                )
                raise QuotexInvalidResponseError(
                    f"No valid candles imported ({len(row_errors)} row errors)."
                )

            exp_sec = _TIMEFRAME_SECONDS.get(tf_clean, 300)
            seq_audit = QuotexNormalizer.validate_series_sequence(raw_candles, expected_interval_seconds=exp_sec)
            sorted_candles = sorted(raw_candles, key=lambda c: c.timestamp_utc)

            # Compute exact incremental upsert stats prior to merging
            existing_before = self.get_candles(canon, tf_clean)
            existing_map = {c.timestamp_utc: c for c in existing_before}
            new_bars_added = 0
            updated_bars = 0
            unchanged_bars = 0
            for nc in sorted_candles:
                prev_c = existing_map.get(nc.timestamp_utc)
                if prev_c is None:
                    new_bars_added += 1
                elif (
                    abs(prev_c.open - nc.open) > 1e-9
                    or abs(prev_c.high - nc.high) > 1e-9
                    or abs(prev_c.low - nc.low) > 1e-9
                    or abs(prev_c.close - nc.close) > 1e-9
                    or abs(prev_c.volume - nc.volume) > 1e-6
                ):
                    updated_bars += 1
                else:
                    unchanged_bars += 1

            total_stored = self.register_candles(canon, tf_clean, sorted_candles, persist=True)
            sorted_stored = self.get_candles(canon, tf_clean)
            stored_seq = QuotexNormalizer.validate_series_sequence(sorted_stored, expected_interval_seconds=exp_sec)
            has_vol = any(c.volume > 0 for c in sorted_candles)
            is_otc_sym = (
                getattr(mapping.asset_type, "value", "") == "PROPRIETARY_OTC"
                or "_OTC" in canon.upper()
                or "_QX" in canon.upper()
            )
            otc_cls_str = "OTC" if is_otc_sym else "NON_OTC"
            orig_src = (
                "AUTHORIZED_PROVIDER"
                if "AUTHORIZED" in origin_clean
                else ("LOCAL_FILE_IMPORT" if src_path_clean else "IN_MEMORY_CONTENT")
            )
            min_ts_s = sorted_stored[0].timestamp_utc.isoformat() if sorted_stored else None
            max_ts_s = sorted_stored[-1].timestamp_utc.isoformat() if sorted_stored else None
            val_status = "PARTIAL" if row_errors else "SUCCESS"

            from intelligence.quotex.quotex_data_quality import QuotexDataQualityEngine
            from intelligence.quotex.quotex_data_validator import classify_series_provenance

            q_assessment = QuotexDataQualityEngine(storage_dir=self.storage_dir).assess_candles(
                sorted_stored,
                canonical_symbol=canon,
                timeframe=tf_clean,
                otc_classification=otc_cls_str,
                duplicate_count=int(seq_audit["duplicate_count"]),
                out_of_order_count=int(seq_audit["out_of_order_count"]),
                raw_quarantine_items=raw_quarantine_items,
                timezone_warnings=timezone_warnings,
                persist_quarantine=True,
            )
            prov_res = classify_series_provenance(
                sorted_stored,
                canonical_symbol=canon,
                import_history=[
                    {
                        "import_id": import_id,
                        "filename": Path(filename).name if filename else "<memory>",
                        "source_origin": origin_clean,
                        "source_path": src_path_clean,
                        "source_evidence": evidence_clean,
                        "file_sha256": content_sha,
                        "timestamp_utc": now_iso,
                        "canonical_symbol": canon,
                        "imported_count": len(raw_candles),
                    }
                ],
            )

            record = {
                "import_id": import_id,
                "timestamp_utc": now_iso,
                "import_timestamp_utc": now_iso,
                "original_source": orig_src,
                "original_filename": Path(filename).name if filename else "<memory>",
                "filename": Path(filename).name if filename else "<memory>",
                "source_path": src_path_clean,
                "raw_archive_path": raw_archive_path,
                "source_declaration": origin_clean,
                "source_origin": origin_clean,
                "source_evidence": evidence_clean,
                "source_file_or_provider": src_path_clean or (Path(filename).name if filename else "USER_IMPORTED"),
                "file_sha256": content_sha,
                "symbol": eff_symbol,
                "instrument": canon,
                "canonical_symbol": canon,
                "otc_classification": otc_cls_str,
                "timeframe": tf_clean,
                "auto_detected_symbol": symbol is None,
                "auto_detected_timeframe": timeframe is None,
                "status": val_status,
                "validation_result": {
                    "status": val_status,
                    "is_valid": len(raw_candles) > 0,
                    "quality_score": q_assessment["quality_score"],
                    "missing_data_pct": q_assessment["missing_data_pct"],
                    "duplicate_count": seq_audit["duplicate_count"],
                    "out_of_order_count": seq_audit["out_of_order_count"],
                    "gap_count": stored_seq["gap_count"],
                    "unexpected_gap_count": q_assessment["unexpected_gap_count"],
                    "legitimate_weekend_gaps": q_assessment["legitimate_weekend_gaps"],
                    "error_count": len(row_errors),
                    "quarantined_count": q_assessment["quarantined_count"],
                    "has_volume": has_vol,
                },
                "incremental_update": {
                    "is_incremental": len(existing_before) > 0,
                    "previous_stored": len(existing_before),
                    "new_bars_added": new_bars_added,
                    "updated_bars": updated_bars,
                    "unchanged_bars": unchanged_bars,
                },
                "candle_timestamps": {
                    "min_utc": min_ts_s,
                    "max_utc": max_ts_s,
                    "count": total_stored,
                },
                "row_count": total_rows,
                "imported_count": len(raw_candles),
                "total_stored": total_stored,
                "error_count": len(row_errors),
                "errors": row_errors[:25],
                "quarantined_count": q_assessment["quarantined_count"],
                "quality_score": q_assessment["quality_score"],
                "missing_data_pct": q_assessment["missing_data_pct"],
                "quality_findings": q_assessment["findings"],
                "duplicate_count": seq_audit["duplicate_count"],
                "out_of_order_count": seq_audit["out_of_order_count"],
                "gap_count": stored_seq["gap_count"],
                "gaps": stored_seq["gaps"][:25],
                "has_volume": has_vol,
                "timezone": source_timezone or "UTC",
                "timezone_assumed_utc": naive_ts_rows > 0,
                "authenticity_tier": prov_res["authenticity_tier"],
                "provenance_tier": prov_res["provenance_tier"],
                "is_genuine_market_data": prov_res["is_genuine_market_data"],
                "is_independently_verified": prov_res["is_independently_verified"],
                "is_user_attested": prov_res["is_user_attested"],
                "user_attested_genuine": "USER_ATTESTED" in origin_clean,
                "provenance_detail": prov_res["provenance_detail"],
                "min_ts": min_ts_s,
                "max_ts": max_ts_s,
                "last_close": sorted_stored[-1].close if sorted_stored else 0.0,
            }
            self._append_import_audit(record)
            return record
        except QuotexClarificationRequiredError:
            raise
        except Exception as exc:
            err_msg = str(exc)
            failed_rec = {
                "import_id": import_id,
                "timestamp_utc": now_iso,
                "filename": Path(filename).name if filename else "<memory>",
                "source_path": src_path_clean,
                "source_origin": origin_clean,
                "source_evidence": evidence_clean,
                "file_sha256": content_sha,
                "symbol": eff_symbol,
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
                "timezone": source_timezone or "UTC",
            }
            self._append_import_audit(failed_rec)
            raise QuotexInvalidResponseError(err_msg) from exc

    @staticmethod
    def _infer_source_origin(
        resolved_path: Path,
        explicit_origin: str | None,
        *,
        attest_genuine_export: bool = False,
    ) -> str:
        """Determine provenance origin without relying on path-alone genuine promotion."""
        if explicit_origin:
            return str(explicit_origin).strip().upper()
        path_low = str(resolved_path).replace("/", "\\").lower()
        sandbox_markers = (
            "\\ant_neural_research\\",
            "sandbox",
            "\\appdata\\local\\temp\\",
            "\\temp\\",
            "\\tmp\\",
            "pytest",
            "\\fixtures\\",
            "\\test_",
            "\\tests\\",
        )
        if any(m in path_low for m in sandbox_markers):
            return "SYNTHETIC_SANDBOX_FILE"
        if attest_genuine_export:
            return "USER_ATTESTED_EXPORT"
        return "UNATTESTED_LOCAL_FILE"

    def import_file(
        self,
        file_path: Path | str,
        symbol: str | None = None,
        timeframe: str | None = None,
        skip_invalid_rows: bool = True,
        source_origin: str | None = None,
        attest_genuine_export: bool = False,
        source_timezone: str | None = None,
        source_evidence: str | None = None,
    ) -> dict[str, Any]:
        """Load, validate, archive, and persist a local CSV or JSON Quotex candle export."""
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            raise QuotexInvalidResponseError(f"Import file not found: {p}")
        sz = p.stat().st_size
        if sz <= 0:
            raise QuotexInvalidResponseError(f"Import file is empty: {p.name}")
        if sz > MAX_IMPORT_BYTES:
            raise QuotexInvalidResponseError(f"Import file exceeds 50 MB limit ({sz:,} bytes).")
        resolved = p.resolve()
        content = resolved.read_text(encoding="utf-8-sig")
        fmt = "json" if resolved.suffix.lower() == ".json" else "csv"
        origin = self._infer_source_origin(
            resolved,
            source_origin,
            attest_genuine_export=attest_genuine_export,
        )
        return self.import_content_audited(
            content=content,
            fmt=fmt,
            symbol=symbol,
            timeframe=timeframe,
            filename=resolved.name,
            skip_invalid_rows=skip_invalid_rows,
            source_path=str(resolved),
            source_origin=origin,
            source_timezone=source_timezone,
            source_evidence=source_evidence,
        )

    def import_multi_instrument_file(
        self,
        file_path: Path | str,
        *,
        timeframe: str | None = None,
        skip_invalid_rows: bool = True,
        attest_genuine_export: bool = False,
        source_timezone: str | None = None,
        source_evidence: str | None = None,
    ) -> dict[str, Any]:
        """Import a multi-instrument CSV/JSON export, partitioning strictly by symbol & OTC track."""
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            raise QuotexInvalidResponseError(f"Import file not found: {p}")
        resolved = p.resolve()
        content = resolved.read_text(encoding="utf-8-sig")
        fmt = "json" if resolved.suffix.lower() == ".json" else "csv"
        origin = self._infer_source_origin(resolved, None, attest_genuine_export=attest_genuine_export)

        groups: dict[str, list[dict[str, Any]]] = {}
        if fmt == "json":
            data = json.loads(content)
            rows = data if isinstance(data, list) else next((data.get(k) for k in ("candles", "data", "history", "bars") if isinstance(data.get(k), list)), [])
            for r in rows:
                if not isinstance(r, dict):
                    continue
                rl = {str(k).strip().lower(): v for k, v in r.items()}
                raw_s = next((rl[k] for k in ("canonical_symbol", "symbol", "instrument", "asset", "pair", "ticker") if rl.get(k)), None)
                m = self.resolve_symbol_flexible(str(raw_s or ""))
                if m is None:
                    continue
                groups.setdefault(m.canonical_symbol, []).append(r)
        else:
            delim = self._sniff_csv_delimiter(content)
            lines = [ln for ln in content.splitlines() if ln.strip()]
            reader = csv.DictReader(lines, delimiter=delim)
            fmap = {fn.strip().lower(): fn for fn in (reader.fieldnames or []) if fn}
            sym_col = next((fmap[k] for k in ("canonical_symbol", "symbol", "instrument", "asset", "pair", "ticker") if k in fmap), None)
            if not sym_col:
                raise QuotexClarificationRequiredError("Multi-instrument CSV requires a symbol/instrument/pair column.")
            for r in reader:
                m = self.resolve_symbol_flexible(str(r.get(sym_col, "")))
                if m is None:
                    continue
                groups.setdefault(m.canonical_symbol, []).append(dict(r))

        if not groups:
            raise QuotexClarificationRequiredError("No recognized Quotex instruments found in multi-instrument export.")

        results: dict[str, Any] = {}
        for canon_sym, sub_rows in sorted(groups.items()):
            sub_json = json.dumps({"canonical_symbol": canon_sym, "candles": sub_rows})
            results[canon_sym] = self.import_content_audited(
                content=sub_json,
                fmt="json",
                symbol=canon_sym,
                timeframe=timeframe,
                filename=resolved.name,
                skip_invalid_rows=skip_invalid_rows,
                source_path=str(resolved),
                source_origin=origin,
                source_timezone=source_timezone,
                source_evidence=source_evidence,
            )
        return {
            "filename": resolved.name,
            "instruments_imported": list(results.keys()),
            "series_count": len(results),
            "results": results,
        }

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
