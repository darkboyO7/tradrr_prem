"""Stage 11 — Unified Genuine Quotex Data Acquisition & Monitored Inbox Pipeline.

Organizes, ingests, audits, and preserves genuine user-supplied Quotex exports cleanly
without creating a duplicate platform or violating execution/API boundaries:
- Supports CSV, JSON, historical `.zip` archives (with strict zip-slip checks),
  single-instrument & multi-instrument exports, incremental updates, and UTC normalization.
- Manages an optional monitored import inbox directory (`<storage_dir>/inbox/`) with
  SHA-256 deduplication (`acquisition_manifest.json`), moving ingested exports to
  `processed_inbox/` and quarantining ambiguous or invalid exports to `quarantine/inbox_ambiguous/`
  so unclarified data is never silently imported or retried infinitely.
- Enforces strict 4-tier provenance (`VERIFIED_SOURCE`, `USER_ATTESTED`,
  `UNKNOWN_PROVENANCE`, `TEST_FIXTURE`) and refuses proxy/external-FX substitution.
"""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
from typing import Any, Callable
import zipfile

from core.logging import get_logger
from core.storage_paths import assert_isolated_storage_write
from intelligence.quotex.quotex_provider import QuotexIntelligenceProvider
from market_data.providers.quotex.exceptions import QuotexClarificationRequiredError

logger = get_logger("quotex_acquisition")

SUPPORTED_EXPORT_EXTENSIONS: frozenset[str] = frozenset({".csv", ".json", ".zip"})
MAX_ARCHIVE_MEMBERS = 64
MAX_ARCHIVE_MEMBER_BYTES = 50 * 1024 * 1024


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class QuotexDataAcquisitionEngine:
    """Unified genuine Quotex data acquisition & monitored inbox orchestrator."""

    def __init__(self, *, provider: QuotexIntelligenceProvider | None = None) -> None:
        self.provider = provider or QuotexIntelligenceProvider.for_runtime()
        self.storage_dir = Path(self.provider.importer.storage_dir)
        assert_isolated_storage_write(self.storage_dir)
        self.inbox_dir = self.storage_dir / "inbox"
        self.processed_dir = self.storage_dir / "processed_inbox"
        self.ambiguous_dir = self.storage_dir / "quarantine" / "inbox_ambiguous"
        self.manifest_path = self.storage_dir / "acquisition_manifest.json"
        for d in (self.inbox_dir, self.processed_dir, self.ambiguous_dir):
            assert_isolated_storage_write(d)
            d.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.recover_interrupted_acquisition()

    def recover_interrupted_acquisition(self) -> dict[str, Any]:
        """Recover safely from interrupted ZIP extractions or partial temp manifests without losing history."""
        cleaned = 0
        tmp_extract = self.storage_dir / "tmp_archive_extract"
        if tmp_extract.exists():
            for child in list(tmp_extract.iterdir()):
                try:
                    assert_isolated_storage_write(child)
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                    cleaned += 1
                except Exception:
                    continue
        for stray in list(self.storage_dir.glob("*.tmp")):
            try:
                assert_isolated_storage_write(stray)
                stray.unlink(missing_ok=True)
                cleaned += 1
            except Exception:
                continue
        return {"cleaned_artifacts": cleaned, "recovered_at_utc": datetime.now(UTC).isoformat()}

    def _load_manifest(self) -> dict[str, Any]:
        default: dict[str, Any] = {
            "schema_version": "QUOTEX-ACQUISITION-v1.0",
            "inbox_dir": str(self.inbox_dir),
            "processed_hashes": {},
            "awaiting_clarification": {},
            "failed_files": {},
            "recent_ingestions": [],
            "last_successful_ingestion_utc": None,
            "last_successful_file": None,
            "total_ingested_files": 0,
            "total_bars_acquired": 0,
            "updated_at_utc": "",
        }
        if not self.manifest_path.exists():
            return default
        try:
            raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged = {**default, **raw}
                merged["inbox_dir"] = str(self.inbox_dir)
                return merged
        except Exception:
            pass
        return default

    def _save_manifest(self, manifest: dict[str, Any]) -> None:
        assert_isolated_storage_write(self.manifest_path)
        manifest["updated_at_utc"] = datetime.now(UTC).isoformat()
        manifest["recent_ingestions"] = list(manifest.get("recent_ingestions") or [])[-50:]
        tmp = self.manifest_path.with_suffix(f".{os.getpid()}.tmp")
        assert_isolated_storage_write(tmp)
        tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.manifest_path)

    def _ingest_single_file_path(
        self,
        p: Path,
        *,
        symbol: str | None = None,
        timeframe: str | None = None,
        skip_invalid_rows: bool = True,
        attest_genuine_export: bool = False,
        source_timezone: str | None = None,
        source_evidence: str | None = None,
        source_origin: str | None = None,
    ) -> dict[str, Any]:
        """Ingest one CSV or JSON file (auto-routing multi-instrument exports cleanly when detected)."""
        importer = self.provider.importer
        resolved = p.resolve()
        content = resolved.read_text(encoding="utf-8-sig")
        fmt = "json" if resolved.suffix.lower() == ".json" else "csv"

        # Probe whether export contains multiple instruments before normal single-series ingestion
        try:
            probe = importer.inspect_export_metadata(content, fmt=fmt, filename=resolved.name)
            det_syms = list(probe.get("detected_symbols") or [])
            if len(det_syms) > 1 and not symbol:
                multi = importer.import_multi_instrument_file(
                    resolved,
                    timeframe=timeframe,
                    skip_invalid_rows=skip_invalid_rows,
                    attest_genuine_export=attest_genuine_export,
                    source_timezone=source_timezone,
                    source_evidence=source_evidence,
                )
                first_res = next(iter((multi.get("results") or {}).values()), {})
                return {
                    "mode": "MULTI_INSTRUMENT",
                    "filename": resolved.name,
                    "series_count": int(multi.get("series_count", 0)),
                    "instruments_imported": list(multi.get("instruments_imported") or []),
                    "imported_count": sum(int(r.get("imported_count", 0)) for r in (multi.get("results") or {}).values()),
                    "authenticity_tier": str(first_res.get("authenticity_tier", "UNKNOWN_PROVENANCE")),
                    "otc_tracks": sorted({str(r.get("otc_classification", "")) for r in (multi.get("results") or {}).values() if r.get("otc_classification")}),
                    "results": multi.get("results", {}),
                }
        except QuotexClarificationRequiredError:
            if not symbol:
                raise

        if source_origin:
            rec = importer.import_file(
                resolved,
                symbol=symbol,
                timeframe=timeframe,
                skip_invalid_rows=skip_invalid_rows,
                source_origin=source_origin,
                attest_genuine_export=attest_genuine_export,
                source_timezone=source_timezone,
                source_evidence=source_evidence,
            )
        else:
            rec = importer.import_file(
                resolved,
                symbol=symbol,
                timeframe=timeframe,
                skip_invalid_rows=skip_invalid_rows,
                attest_genuine_export=attest_genuine_export,
                source_timezone=source_timezone,
                source_evidence=source_evidence,
            )
        return {
            "mode": "SINGLE_SERIES",
            "filename": resolved.name,
            "canonical_symbol": rec.get("canonical_symbol"),
            "otc_classification": rec.get("otc_classification"),
            "timeframe": rec.get("timeframe"),
            "imported_count": int(rec.get("imported_count", 0)),
            "new_bars_added": int(((rec.get("incremental_update") or {}).get("new_bars_added")) or rec.get("imported_count", 0)),
            "duplicate_count": int(rec.get("duplicate_count", 0)),
            "gap_count": int(rec.get("gap_count", 0)),
            "quarantined_count": int(rec.get("quarantined_count", 0)),
            "authenticity_tier": rec.get("authenticity_tier", "UNKNOWN_PROVENANCE"),
            "is_genuine_market_data": bool(rec.get("is_genuine_market_data", False)),
            "file_sha256": rec.get("file_sha256", ""),
            "raw_archive_path": rec.get("raw_archive_path", ""),
            "record": rec,
        }

    def ingest_export(
        self,
        file_path: Path | str,
        *,
        symbol: str | None = None,
        timeframe: str | None = None,
        skip_invalid_rows: bool = True,
        attest_genuine_export: bool = False,
        source_timezone: str | None = None,
        source_evidence: str | None = None,
        source_origin: str | None = None,
    ) -> dict[str, Any]:
        """Acquire CSV, JSON, or ZIP historical archive and record immutable acquisition state."""
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            raise FileNotFoundError(f"Export file not found: {p}")
        ext = p.suffix.lower()
        if ext not in SUPPORTED_EXPORT_EXTENSIONS:
            raise ValueError(f"Unsupported Quotex export format '{ext}'. Supported: {sorted(SUPPORTED_EXPORT_EXTENSIONS)}")

        file_sha = _file_sha256(p)
        now_iso = datetime.now(UTC).isoformat()

        if ext == ".zip":
            sub_dir = self.storage_dir / "tmp_archive_extract" / file_sha[:12]
            assert_isolated_storage_write(sub_dir)
            if sub_dir.exists():
                shutil.rmtree(sub_dir, ignore_errors=True)
            sub_dir.mkdir(parents=True, exist_ok=True)
            sub_results: list[dict[str, Any]] = []
            sub_errors: list[dict[str, Any]] = []
            try:
                with zipfile.ZipFile(p, "r") as zf:
                    members = [m for m in zf.infolist() if not m.is_dir()][:MAX_ARCHIVE_MEMBERS]
                    for m in members:
                        m_ext = Path(m.filename).suffix.lower()
                        if m_ext not in (".csv", ".json") or m.file_size > MAX_ARCHIVE_MEMBER_BYTES:
                            continue
                        safe_target = (sub_dir / Path(m.filename).name).resolve()
                        if not safe_target.is_relative_to(sub_dir.resolve()):
                            continue
                        with zf.open(m, "r") as src_f, safe_target.open("wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)
                        try:
                            sub_results.append(
                                self._ingest_single_file_path(
                                    safe_target,
                                    symbol=symbol,
                                    timeframe=timeframe,
                                    skip_invalid_rows=skip_invalid_rows,
                                    attest_genuine_export=attest_genuine_export,
                                    source_timezone=source_timezone,
                                    source_evidence=source_evidence or f"ZIP:{p.name}",
                                    source_origin=source_origin,
                                )
                            )
                        except Exception as exc:
                            sub_errors.append({"member": m.filename, "error": str(exc)})
            finally:
                shutil.rmtree(sub_dir, ignore_errors=True)

            if len(sub_results) == 0 and sub_errors:
                raise RuntimeError(f"ZIP archive ingestion failed: {sub_errors[0]['error']}")

            tiers = {str(r.get("authenticity_tier", "UNKNOWN_PROVENANCE")) for r in sub_results}
            zip_tier = next(iter(tiers)) if len(tiers) == 1 else ("MIXED" if tiers else "UNKNOWN_PROVENANCE")
            out = {
                "mode": "ARCHIVE_ZIP",
                "filename": p.name,
                "file_sha256": file_sha,
                "members_ingested": len(sub_results),
                "members_failed": len(sub_errors),
                "imported_count": sum(int(r.get("imported_count", 0)) for r in sub_results),
                "duplicate_count": sum(int(r.get("duplicate_count", 0)) for r in sub_results),
                "gap_count": sum(int(r.get("gap_count", 0)) for r in sub_results),
                "quarantined_count": sum(int(r.get("quarantined_count", 0)) for r in sub_results),
                "authenticity_tier": zip_tier,
                "otc_tracks": sorted({str(r.get("otc_classification", "")) for r in sub_results if r.get("otc_classification")}),
                "results": sub_results,
                "errors": sub_errors,
                "ingested_at_utc": now_iso,
            }
        else:
            out = self._ingest_single_file_path(
                p,
                symbol=symbol,
                timeframe=timeframe,
                skip_invalid_rows=skip_invalid_rows,
                attest_genuine_export=attest_genuine_export,
                source_timezone=source_timezone,
                source_evidence=source_evidence,
                source_origin=source_origin,
            )
            out["file_sha256"] = out.get("file_sha256") or file_sha
            out["ingested_at_utc"] = now_iso

        with self._lock:
            man = self._load_manifest()
            imp_cnt = int(out.get("imported_count", 0))
            dup_cnt = int(out.get("duplicate_count", 0))
            if imp_cnt > 0 or dup_cnt > 0:
                man.setdefault("processed_hashes", {})[file_sha] = {
                    "filename": p.name,
                    "ingested_at_utc": now_iso,
                    "mode": out.get("mode"),
                    "imported_count": imp_cnt,
                    "duplicate_count": dup_cnt,
                    "quarantined_count": int(out.get("quarantined_count", 0)),
                    "authenticity_tier": out.get("authenticity_tier", "UNKNOWN_PROVENANCE"),
                }
            if imp_cnt > 0:
                man["last_successful_ingestion_utc"] = now_iso
                man["last_successful_file"] = p.name
                man["total_ingested_files"] = int(man.get("total_ingested_files", 0)) + 1
                man["total_bars_acquired"] = int(man.get("total_bars_acquired", 0)) + imp_cnt
            man.setdefault("recent_ingestions", []).append({
                "timestamp_utc": now_iso,
                "filename": p.name,
                "file_sha256": file_sha[:16],
                "mode": out.get("mode"),
                "imported_count": imp_cnt,
                "quarantined_count": int(out.get("quarantined_count", 0)),
                "authenticity_tier": out.get("authenticity_tier", "UNKNOWN_PROVENANCE"),
            })
            self._save_manifest(man)
        return out

    def scan_and_ingest_inbox(
        self,
        *,
        attest_genuine_export: bool = False,
        source_timezone: str | None = None,
        source_origin: str | None = None,
        move_processed: bool = True,
        progress_cb: Callable[[int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Scan monitored inbox for new CSV/JSON/ZIP exports, ingest valid files, quarantine ambiguous ones."""
        self.recover_interrupted_acquisition()
        with self._lock:
            man = self._load_manifest()
            processed_hashes: dict[str, Any] = dict(man.get("processed_hashes") or {})
            candidates = sorted(
                p for p in self.inbox_dir.iterdir()
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXPORT_EXTENSIONS
            )

        if not candidates:
            return {
                "status": "INBOX_EMPTY",
                "inbox_dir": str(self.inbox_dir),
                "scanned_count": 0,
                "ingested_count": 0,
                "skipped_duplicate_count": 0,
                "clarification_required_count": 0,
                "failed_count": 0,
                "details": [],
            }

        ingested: list[dict[str, Any]] = []
        skipped: list[str] = []
        clarifications: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []

        total = len(candidates)
        for idx, cand_path in enumerate(candidates):
            if cancel_check and cancel_check():
                break
            if progress_cb:
                progress_cb(min(95, 10 + int((idx + 1) * 80 / max(1, total))), f"Processing inbox file {cand_path.name}...")

            f_sha = _file_sha256(cand_path)
            if f_sha in processed_hashes:
                skipped.append(cand_path.name)
                if move_processed:
                    dst = self.processed_dir / cand_path.name
                    if not dst.exists():
                        shutil.move(str(cand_path), str(dst))
                continue

            try:
                res = self.ingest_export(
                    cand_path,
                    attest_genuine_export=attest_genuine_export,
                    source_timezone=source_timezone,
                    source_evidence=f"INBOX:{cand_path.name}",
                    source_origin=source_origin,
                )
                ingested.append({"filename": cand_path.name, **{k: v for k, v in res.items() if k != "record"}})
                if move_processed:
                    dst = self.processed_dir / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{cand_path.name}"
                    assert_isolated_storage_write(dst)
                    shutil.move(str(cand_path), str(dst))
            except QuotexClarificationRequiredError as clar_exc:
                c_info = dict(getattr(clar_exc, "clarification", {}) or {})
                clar_rec = {
                    "filename": cand_path.name,
                    "file_sha256": f_sha,
                    "clarification": c_info,
                    "detected_at_utc": datetime.now(UTC).isoformat(),
                }
                clarifications.append(clar_rec)
                if move_processed:
                    q_dst = self.ambiguous_dir / cand_path.name
                    assert_isolated_storage_write(q_dst)
                    shutil.move(str(cand_path), str(q_dst))
                with self._lock:
                    man = self._load_manifest()
                    man.setdefault("awaiting_clarification", {})[cand_path.name] = clar_rec
                    self._save_manifest(man)
            except Exception as exc:
                err_rec = {
                    "filename": cand_path.name,
                    "file_sha256": f_sha,
                    "error": str(exc),
                    "detected_at_utc": datetime.now(UTC).isoformat(),
                }
                failed.append(err_rec)
                if move_processed:
                    q_dst = self.ambiguous_dir / f"ERR_{cand_path.name}"
                    assert_isolated_storage_write(q_dst)
                    shutil.move(str(cand_path), str(q_dst))
                with self._lock:
                    man = self._load_manifest()
                    man.setdefault("failed_files", {})[cand_path.name] = err_rec
                    self._save_manifest(man)

        if progress_cb:
            progress_cb(100, f"Inbox scan finished: {len(ingested)} ingested, {len(clarifications)} need clarification.")
        return {
            "status": "INBOX_SCAN_COMPLETED",
            "inbox_dir": str(self.inbox_dir),
            "scanned_count": total,
            "ingested_count": len(ingested),
            "skipped_duplicate_count": len(skipped),
            "clarification_required_count": len(clarifications),
            "failed_count": len(failed),
            "ingested": ingested,
            "skipped_duplicates": skipped,
            "clarifications_needed": clarifications,
            "failed": failed,
        }

    def get_acquisition_status(self) -> dict[str, Any]:
        """Return full monitored-inbox, recent-ingestion, provenance & external-boundary status."""
        rec_info = self.recover_interrupted_acquisition()
        with self._lock:
            man = self._load_manifest()
            pending_inbox = sorted(
                p.name for p in self.inbox_dir.iterdir()
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXPORT_EXTENSIONS
            )
            processed_count = len(list(self.processed_dir.iterdir())) if self.processed_dir.exists() else 0
            quarantined_inbox_count = len(list(self.ambiguous_dir.iterdir())) if self.ambiguous_dir.exists() else 0
            proc_hashes = dict(man.get("processed_hashes") or {})
            ver_files = sum(1 for v in proc_hashes.values() if isinstance(v, dict) and v.get("authenticity_tier") == "VERIFIED_SOURCE")
            att_files = sum(1 for v in proc_hashes.values() if isinstance(v, dict) and v.get("authenticity_tier") == "USER_ATTESTED")
            series_meta = list(self.provider.importer.list_imported_series())
            imp_instruments = sorted({str(m.get("canonical_symbol", "")) for m in series_meta if m.get("canonical_symbol")})
            from market_data.providers.quotex.provider import QuotexMarketDataProvider

            mp = QuotexMarketDataProvider.get_instance()
            boundary = (
                mp.get_external_data_boundary_report()
                if hasattr(mp, "get_external_data_boundary_report")
                else mp.get_authorized_live_mode_status()
            )
        return {
            "schema_version": man.get("schema_version", "QUOTEX-ACQUISITION-v1.0"),
            "storage_dir": str(self.storage_dir),
            "inbox_dir": str(self.inbox_dir),
            "processed_dir": str(self.processed_dir),
            "ambiguous_dir": str(self.ambiguous_dir),
            "pending_inbox_files": pending_inbox,
            "pending_inbox_count": len(pending_inbox),
            "processed_files_archived": processed_count,
            "quarantined_inbox_files_count": quarantined_inbox_count,
            "verified_source_files_count": ver_files,
            "user_attested_files_count": att_files,
            "imported_instrument_count": len(imp_instruments),
            "imported_instruments": imp_instruments,
            "awaiting_clarification_count": len(man.get("awaiting_clarification") or {}),
            "awaiting_clarification": man.get("awaiting_clarification") or {},
            "failed_count": len(man.get("failed_files") or {}),
            "last_successful_ingestion_utc": man.get("last_successful_ingestion_utc"),
            "last_successful_file": man.get("last_successful_file"),
            "total_ingested_files": int(man.get("total_ingested_files", 0)),
            "total_bars_acquired": int(man.get("total_bars_acquired", 0)),
            "recent_ingestions": list(man.get("recent_ingestions") or [])[-10:],
            "recovered_temp_artifacts_cleaned": int(rec_info.get("cleaned_artifacts", 0)),
            "interrupted_recovery_safe": True,
            "external_boundary": boundary,
            "execution_quarantined": True,
        }
