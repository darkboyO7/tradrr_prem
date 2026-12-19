"""Stage 09 — Advanced Candle & Data Quality Intelligence + Non-Destructive Quarantine.

Audits Quotex candle sequences across 12 data-quality checks without deleting
questionable records:
- Missing bars & expected weekend discontinuities vs unexpected intraday gaps
- Duplicate timestamps & out-of-order rows
- OHLC relationship violations & invalid/suspicious volume
- Abnormal price jumps vs robust local scale (separating legitimate volatility
  expansion from isolated single-bar outlier corruption)
- Suspiciously repeated/frozen OHLC values & flat synthetic/robotic ramps
- Timestamp grid misalignment & timezone jump heuristics

Preserves questionable/corrupted records non-destructively inside
`<storage_dir>/quarantine/quarantined_candles.jsonl` with explanations and original values.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import threading
from typing import Any

import numpy as np

from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_quotex_import_dir,
    resolve_storage_path,
)
from market_data.providers.quotex.models import QuotexCandle, QuotexDataStatus

_TIMEFRAME_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}


def _is_weekend_fx_closure(prev_dt: datetime, curr_dt: datetime, otc_track: str) -> bool:
    """Distinguish legitimate NON_OTC weekend FX market closures from unexpected intraday holes."""
    if otc_track == "OTC":
        return False  # OTC synthetic feeds claim continuous 24/7 operation
    delta_h = (curr_dt - prev_dt).total_seconds() / 3600.0
    if not (32.0 <= delta_h <= 62.0):
        return False
    prev_wd = prev_dt.weekday()  # Mon=0 .. Fri=4, Sat=5, Sun=6
    curr_wd = curr_dt.weekday()
    return (prev_wd in (4, 5)) and (curr_wd in (6, 0))


class QuotexDataQualityEngine:
    """Comprehensive Stage 09 data-quality assessor & non-destructive quarantine manager."""

    def __init__(self, storage_dir: Path | str | None = None) -> None:
        self.storage_dir = resolve_storage_path(
            storage_dir,
            repo_default_path=PROD_DATA_DIR / "universe" / "quotex",
            priority_env_file_vars=("JARVIS_QUOTEX_IMPORT_DIR",),
            env_dir_resolver=get_quotex_import_dir,
        )
        assert_isolated_storage_write(self.storage_dir)
        self.quarantine_dir = self.storage_dir / "quarantine"
        self.quarantine_path = self.quarantine_dir / "quarantined_candles.jsonl"
        self._lock = threading.RLock()

    def _append_quarantine_records(self, items: list[dict[str, Any]]) -> int:
        """Append unique quarantined records non-destructively inside isolated storage."""
        if not items:
            return 0
        assert_isolated_storage_write(self.quarantine_path)
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            existing_keys: set[str] = set()
            if self.quarantine_path.exists():
                for line in self.quarantine_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict) and obj.get("quarantine_key"):
                            existing_keys.add(str(obj["quarantine_key"]))
                    except json.JSONDecodeError:
                        continue
            added = 0
            with self.quarantine_path.open("a", encoding="utf-8") as fh:
                for it in items:
                    qk = str(it.get("quarantine_key", ""))
                    if qk and qk in existing_keys:
                        continue
                    fh.write(json.dumps(it, ensure_ascii=False) + "\n")
                    if qk:
                        existing_keys.add(qk)
                    added += 1
                fh.flush()
                os.fsync(fh.fileno())
            return added

    def get_quarantined_records(self, symbol: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if not self.quarantine_path.exists():
            return []
        sym_u = symbol.strip().upper() if symbol else None
        if sym_u and not sym_u.startswith("QUOTEX:"):
            sym_u = f"QUOTEX:{sym_u}"
        out: list[dict[str, Any]] = []
        with self._lock:
            for line in self.quarantine_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if sym_u and str(obj.get("canonical_symbol", "")).upper() != sym_u:
                    continue
                out.append(obj)
        out.reverse()
        return out[: max(1, limit)]

    def assess_candles(
        self,
        candles: list[QuotexCandle],
        *,
        canonical_symbol: str,
        timeframe: str,
        otc_classification: str = "NON_OTC",
        duplicate_count: int = 0,
        out_of_order_count: int = 0,
        raw_quarantine_items: list[dict[str, Any]] | None = None,
        timezone_warnings: list[str] | None = None,
        persist_quarantine: bool = False,
    ) -> dict[str, Any]:
        """Audit candle data quality across 12 checks and quarantine questionable records non-destructively."""
        tf_clean = str(timeframe or "5m").strip().lower()
        tf_sec = _TIMEFRAME_SECONDS.get(tf_clean, 300)
        track = "OTC" if str(otc_classification or "").upper() == "OTC" else "NON_OTC"
        canon = str(canonical_symbol or "").strip().upper()
        now_iso = datetime.now(UTC).isoformat()

        quarantined: list[dict[str, Any]] = []
        for raw_item in (raw_quarantine_items or []):
            q_rec = dict(raw_item)
            q_rec.setdefault("recorded_at_utc", now_iso)
            q_rec.setdefault("canonical_symbol", canon)
            q_rec.setdefault("timeframe", tf_clean)
            q_rec.setdefault("otc_classification", track)
            q_rec.setdefault(
                "quarantine_key",
                f"{canon}|{tf_clean}|{q_rec.get('category', 'RAW')}|{q_rec.get('line', '')}|{str(q_rec.get('reason', ''))[:48]}",
            )
            quarantined.append(q_rec)

        if not candles:
            if persist_quarantine and quarantined:
                self._append_quarantine_records(quarantined)
            return {
                "canonical_symbol": canon,
                "timeframe": tf_clean,
                "otc_classification": track,
                "candle_count": 0,
                "quality_score": 0.0,
                "missing_data_pct": 100.0,
                "missing_bar_estimate": 0,
                "duplicate_count": int(duplicate_count),
                "out_of_order_count": int(out_of_order_count),
                "ohlc_violation_count": 0,
                "invalid_volume_count": 0,
                "abnormal_jump_count": 0,
                "legitimate_volatility_burst_count": 0,
                "isolated_spike_corruption_count": 0,
                "repeated_value_streak_max": 0,
                "flat_synthetic_detected": False,
                "robotic_ramp_detected": False,
                "grid_misaligned_count": 0,
                "timezone_anomaly_count": len(timezone_warnings or []),
                "legitimate_weekend_gaps": 0,
                "unexpected_gap_count": 0,
                "quarantined_count": len(quarantined),
                "findings": [
                    {
                        "severity": "HIGH",
                        "category": "EMPTY_SERIES",
                        "classification": "MISSING_DATA",
                        "detail": "Zero candles present in dataset.",
                    }
                ],
                "quarantined_sample": quarantined[:25],
            }

        ordered = sorted(candles, key=lambda c: c.timestamp_utc)
        n = len(ordered)

        ohlc_violations = 0
        invalid_vol_count = 0
        grid_misaligned = 0
        tz_anomalies = len(timezone_warnings or [])

        # 1. Per-bar OHLC, volume & timestamp grid checks
        for c in ordered:
            ok_ohlc, ohlc_msg = c.verify_ohlc_invariants()
            finite_ok = all(math.isfinite(float(x)) for x in (c.open, c.high, c.low, c.close, c.volume))
            if (not ok_ohlc) or (not finite_ok) or c.data_status == QuotexDataStatus.INVALID:
                ohlc_violations += 1
                quarantined.append({
                    "quarantine_key": f"{canon}|{tf_clean}|OHLC_CORRUPTION|{c.timestamp_utc.isoformat()}",
                    "recorded_at_utc": now_iso,
                    "canonical_symbol": canon,
                    "timeframe": tf_clean,
                    "otc_classification": track,
                    "timestamp_utc": c.timestamp_utc.isoformat(),
                    "category": "OHLC_CORRUPTION",
                    "severity": "HIGH",
                    "reason": ohlc_msg if not ok_ohlc else "Non-finite OHLCV or INVALID status.",
                    "original_record": c.model_dump(mode="json"),
                    "preserved_not_deleted": True,
                })
            if (not math.isfinite(float(c.volume))) or float(c.volume) < 0.0:
                invalid_vol_count += 1
            if tf_sec < 86400:
                epoch_s = int(round(c.timestamp_utc.timestamp()))
                if (epoch_s % tf_sec) != 0:
                    grid_misaligned += 1

        # 2. Sequence gap audit distinguishing legitimate FX weekend closures from unexpected gaps
        legitimate_weekend_gaps = 0
        unexpected_gaps = 0
        missing_bar_est = 0
        unexpected_gap_details: list[dict[str, Any]] = []
        for i in range(1, n):
            prev_dt = ordered[i - 1].timestamp_utc
            curr_dt = ordered[i].timestamp_utc
            delta_s = (curr_dt - prev_dt).total_seconds()
            if delta_s <= 0:
                continue
            if delta_s > tf_sec * 1.5:
                if _is_weekend_fx_closure(prev_dt, curr_dt, track):
                    legitimate_weekend_gaps += 1
                else:
                    unexpected_gaps += 1
                    est = max(1, int(round(delta_s / tf_sec)) - 1)
                    missing_bar_est += est
                    if len(unexpected_gap_details) < 10:
                        unexpected_gap_details.append({
                            "from_utc": prev_dt.isoformat(),
                            "to_utc": curr_dt.isoformat(),
                            "missing_bars_est": est,
                        })

        total_expected = max(n, n + missing_bar_est)
        missing_data_pct = round(min(100.0, (missing_bar_est / total_expected) * 100.0), 2) if total_expected > 0 else 0.0

        # 3. Abnormal price jump analysis vs local MAD scale
        closes = np.array([float(c.close) for c in ordered], dtype=float)
        highs = np.array([float(c.high) for c in ordered], dtype=float)
        lows = np.array([float(c.low) for c in ordered], dtype=float)
        bar_ranges = np.maximum(highs - lows, np.abs(np.concatenate([[0.0], np.diff(closes)])))

        legit_bursts = 0
        isolated_spikes = 0
        abnormal_jumps = 0
        if n >= 25:
            abs_rets = np.abs(np.diff(closes) / np.maximum(closes[:-1], 1e-9))
            for idx in range(20, len(abs_rets)):
                win = abs_rets[idx - 20 : idx]
                med = float(np.median(win))
                mad = float(np.median(np.abs(win - med)))
                scale = max(med + 2.5 * mad, float(np.quantile(win, 0.75)) * 1.5, 1e-5)
                if abs_rets[idx] > 6.5 * scale:
                    abnormal_jumps += 1
                    # Check whether bar i+1 reverts >= 85% of the jump (outlier spike corruption vs genuine break)
                    jump = closes[idx + 1] - closes[idx]
                    next_move = (closes[idx + 2] - closes[idx + 1]) if (idx + 2 < n) else 0.0
                    reverted = abs(jump) > 1e-9 and (next_move / (-jump)) >= 0.85
                    follow_vol = (idx + 2 < n) and (bar_ranges[idx + 2] >= 0.45 * abs(jump))
                    if reverted and abs_rets[idx] > 9.0 * scale:
                        isolated_spikes += 1
                        bad_c = ordered[idx + 1]
                        quarantined.append({
                            "quarantine_key": f"{canon}|{tf_clean}|ISOLATED_SPIKE_CORRUPTION|{bad_c.timestamp_utc.isoformat()}",
                            "recorded_at_utc": now_iso,
                            "canonical_symbol": canon,
                            "timeframe": tf_clean,
                            "otc_classification": track,
                            "timestamp_utc": bad_c.timestamp_utc.isoformat(),
                            "category": "ISOLATED_SPIKE_CORRUPTION",
                            "severity": "HIGH",
                            "reason": f"Isolated {abs_rets[idx]/scale:.1f}x local volatility jump immediately reverting next bar.",
                            "original_record": bad_c.model_dump(mode="json"),
                            "preserved_not_deleted": True,
                        })
                    elif follow_vol or not reverted:
                        legit_bursts += 1

        # 4. Suspicious repeated candles / frozen plateau vs flat synthetic & robotic ramps
        repeated_streak = 1
        max_repeated_streak = 1
        streak_start_idx = 0
        frozen_quarantined_cnt = 0
        for i in range(1, n):
            same_ohlc = (
                abs(ordered[i].open - ordered[i - 1].open) <= 1e-9
                and abs(ordered[i].high - ordered[i - 1].high) <= 1e-9
                and abs(ordered[i].low - ordered[i - 1].low) <= 1e-9
                and abs(ordered[i].close - ordered[i - 1].close) <= 1e-9
            )
            if same_ohlc:
                repeated_streak += 1
                if repeated_streak > max_repeated_streak:
                    max_repeated_streak = repeated_streak
                if repeated_streak == 8 and frozen_quarantined_cnt < 5:
                    frozen_quarantined_cnt += 1
                    st_c = ordered[i]
                    quarantined.append({
                        "quarantine_key": f"{canon}|{tf_clean}|FROZEN_OHLC_PLATEAU|{st_c.timestamp_utc.isoformat()}",
                        "recorded_at_utc": now_iso,
                        "canonical_symbol": canon,
                        "timeframe": tf_clean,
                        "otc_classification": track,
                        "timestamp_utc": st_c.timestamp_utc.isoformat(),
                        "category": "SUSPECT_REPEATED_VALUES",
                        "severity": "MEDIUM",
                        "reason": f"Identical OHLC values repeated across >= {repeated_streak} consecutive bars (from {ordered[streak_start_idx].timestamp_utc.isoformat()}).",
                        "original_record": st_c.model_dump(mode="json"),
                        "preserved_not_deleted": True,
                    })
            else:
                repeated_streak = 1
                streak_start_idx = i

        flat_synthetic = bool(n >= 15 and (float(np.max(closes)) - float(np.min(closes))) <= 1e-12)
        robotic_ramp = False
        if n >= 20:
            diffs = np.diff(closes)
            zero_wicks = sum(
                1 for c in ordered
                if abs(float(c.high) - max(float(c.open), float(c.close))) <= 1e-12
                and abs(min(float(c.open), float(c.close)) - float(c.low)) <= 1e-12
            )
            if abs(float(np.mean(diffs))) > 0.0 and float(np.std(diffs)) <= 1e-10 and (zero_wicks / n) >= 0.90:
                robotic_ramp = True

        # Uniform synthetic non-zero volume check
        nonzero_vols = [float(c.volume) for c in ordered if float(c.volume) > 0.0]
        suspicious_uniform_vol = len(nonzero_vols) >= 20 and len(set(round(v, 4) for v in nonzero_vols)) == 1

        # 5. Structured findings
        findings: list[dict[str, Any]] = []
        if flat_synthetic or robotic_ramp:
            findings.append({
                "severity": "CRITICAL",
                "category": "SYNTHETIC_SEQUENCE",
                "classification": "QUARANTINED_SYNTHETIC",
                "detail": "Flat or zero-wick robotic linear price sequence detected.",
            })
        if ohlc_violations > 0:
            findings.append({
                "severity": "HIGH",
                "category": "OHLC_INVARIANT",
                "classification": "QUARANTINED_CORRUPTION",
                "detail": f"{ohlc_violations} candle(s) violated OHLC/numeric invariants and were quarantined.",
            })
        if isolated_spikes > 0:
            findings.append({
                "severity": "HIGH",
                "category": "SPIKE_CORRUPTION",
                "classification": "QUARANTINED_CORRUPTION",
                "detail": f"{isolated_spikes} isolated self-reverting spike outlier(s) quarantined.",
            })
        if legit_bursts > 0:
            findings.append({
                "severity": "INFO",
                "category": "VOLATILITY_EXPANSION",
                "classification": "LEGITIMATE_MARKET_BEHAVIOR",
                "detail": f"{legit_bursts} legitimate high-volatility expansion move(s) distinguished from data corruption.",
            })
        if legitimate_weekend_gaps > 0:
            findings.append({
                "severity": "INFO",
                "category": "WEEKEND_DISCONTINUITY",
                "classification": "LEGITIMATE_MARKET_BEHAVIOR",
                "detail": f"{legitimate_weekend_gaps} expected NON_OTC FX weekend rollover closure(s) preserved without corruption penalty.",
            })
        if unexpected_gaps > 0:
            findings.append({
                "severity": "MEDIUM",
                "category": "UNEXPECTED_GAPS",
                "classification": "MISSING_DATA",
                "detail": f"{unexpected_gaps} unexpected gap(s) (~{missing_bar_est} missing bars; {missing_data_pct:.1f}% missing).",
            })
        if max_repeated_streak >= 6:
            findings.append({
                "severity": "MEDIUM",
                "category": "REPEATED_VALUES",
                "classification": "SUSPECT_ANOMALY",
                "detail": f"Max consecutive identical OHLC plateau={max_repeated_streak} bars.",
            })
        if grid_misaligned > 0:
            findings.append({
                "severity": "LOW",
                "category": "TIMESTAMP_GRID",
                "classification": "SUSPECT_ANOMALY",
                "detail": f"{grid_misaligned}/{n} timestamp(s) deviate from {tf_clean} canonical open grid.",
            })
        if duplicate_count > 0 or out_of_order_count > 0:
            findings.append({
                "severity": "LOW",
                "category": "SEQUENCE_ORDER",
                "classification": "NORMALIZED_AUDIT",
                "detail": f"Normalized {duplicate_count} duplicate(s) and {out_of_order_count} out-of-order row(s).",
            })
        if tz_anomalies > 0:
            findings.append({
                "severity": "MEDIUM",
                "category": "TIMEZONE_AUDIT",
                "classification": "SUSPECT_ANOMALY",
                "detail": f"{tz_anomalies} timezone assumption/warning note(s) logged during normalization.",
            })
        if suspicious_uniform_vol:
            findings.append({
                "severity": "LOW",
                "category": "SYNTHETIC_VOLUME",
                "classification": "SUSPECT_ANOMALY",
                "detail": "Uniform constant non-zero volume across >= 20 bars suggests synthetic placeholder volume.",
            })

        # 6. Compute balanced 0..100 quality score (never penalizes legitimate weekend FX closures or volatility bursts)
        score = 100.0
        score -= min(28.0, missing_data_pct * 1.1)
        score -= min(30.0, ohlc_violations * 8.0)
        score -= min(22.0, isolated_spikes * 9.0)
        score -= min(18.0, max(0, max_repeated_streak - 4) * 2.2)
        score -= min(12.0, (grid_misaligned / max(1, n)) * 35.0)
        score -= min(10.0, invalid_vol_count * 3.0)
        score -= min(8.0, tz_anomalies * 2.5)
        score -= min(6.0, len(raw_quarantine_items or []) * 1.5)
        if flat_synthetic or robotic_ramp:
            score = min(score, 15.0)
        quality_score = round(max(0.0, min(100.0, score)), 2)

        added_q = 0
        if persist_quarantine and quarantined:
            added_q = self._append_quarantine_records(quarantined)

        return {
            "canonical_symbol": canon,
            "timeframe": tf_clean,
            "otc_classification": track,
            "candle_count": n,
            "quality_score": quality_score,
            "missing_data_pct": missing_data_pct,
            "missing_bar_estimate": missing_bar_est,
            "duplicate_count": int(duplicate_count),
            "out_of_order_count": int(out_of_order_count),
            "ohlc_violation_count": ohlc_violations,
            "invalid_volume_count": invalid_vol_count,
            "abnormal_jump_count": abnormal_jumps,
            "legitimate_volatility_burst_count": legit_bursts,
            "isolated_spike_corruption_count": isolated_spikes,
            "repeated_value_streak_max": max_repeated_streak,
            "flat_synthetic_detected": flat_synthetic,
            "robotic_ramp_detected": robotic_ramp,
            "suspicious_uniform_volume": suspicious_uniform_vol,
            "grid_misaligned_count": grid_misaligned,
            "timezone_anomaly_count": tz_anomalies,
            "legitimate_weekend_gaps": legitimate_weekend_gaps,
            "unexpected_gap_count": unexpected_gaps,
            "unexpected_gap_details": unexpected_gap_details,
            "quarantined_count": len(quarantined),
            "quarantined_newly_persisted": added_q,
            "findings": findings,
            "quarantined_sample": quarantined[:25],
        }
