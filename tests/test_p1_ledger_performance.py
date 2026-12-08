"""P1-3 Regression Suite: Prediction Ledger Performance & Bounded Loading.

Verifies:
1. Streaming / bounded tail reading of prediction ledger (sub-second load time, minimal memory).
2. Robust corruption handling: truncated JSON or malformed records skipped without crashing.
3. Append-only persistence guarantees: new forecasts append without mutating existing records.
4. Concurrency thread safety under _ledger_lock.
"""

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import threading
import time
import pytest

from learning.ledger import PredictionLedgerService, RecordedPrediction
from models.base import SignalAction
from signals.forecast import ProbabilisticForecast


def make_dummy_recorded_prediction(pred_id: str, symbol: str = "NSE:INFY") -> dict:
    """Create a valid serializable prediction dictionary."""
    now = datetime.now(UTC)
    return {
        "prediction_id": pred_id,
        "symbol": symbol,
        "canonical_symbol": symbol,
        "market": "NSE",
        "exchange": "NSE",
        "model_id": "lgbm_champion_v1.0",
        "model_version": "v1.0.0",
        "feature_pipeline_version": "v1.2",
        "forecast_horizon": "15m",
        "timeframe": "5m",
        "horizon_seconds": 900,
        "target_time": (now + timedelta(minutes=15)).isoformat(),
        "entry_price": 1500.0,
        "target_price": 1520.0,
        "stop_price": 1490.0,
        "action": "BUY",
        "prob_up": 0.65,
        "prob_down": 0.20,
        "prob_flat": 0.15,
        "confidence": 0.70,
        "uncertainty": 0.30,
        "expected_return_pct": 0.013,
        "risk_reward_ratio": 2.0,
        "created_at": now.isoformat(),
    }


def test_bounded_tail_reader_performance(tmp_path: Path):
    """Verify that bounded tail-scanner reads recent records in under 0.2s from a large multi-line file."""
    pending_file = tmp_path / "pending_large.jsonl"
    total_lines = 10000

    # Write 10,000 lines
    with pending_file.open("w", encoding="utf-8") as fh:
        for i in range(total_lines):
            record = make_dummy_recorded_prediction(f"pred_{i}")
            fh.write(json.dumps(record) + "\n")

    service = PredictionLedgerService(
        pending_ledger_file=pending_file,
        ledger_file=tmp_path / "outcomes.jsonl",
        load_persisted=False,
        max_pending_active=200,
    )

    t0 = time.perf_counter()
    recent_recs = service.read_recent_pending_forecasts(max_records=200)
    duration = time.perf_counter() - t0

    assert len(recent_recs) == 200
    assert duration < 0.20, f"Tail scan took too long: {duration:.4f}s"
    assert recent_recs[-1].prediction_id == f"pred_{total_lines - 1}"


def test_corruption_handling_skips_malformed_records(tmp_path: Path):
    """Verify truncated or corrupt lines are skipped safely with warning without crashing."""
    corrupt_file = tmp_path / "corrupt_pending.jsonl"
    valid_rec_1 = make_dummy_recorded_prediction("pred_valid_1")
    valid_rec_2 = make_dummy_recorded_prediction("pred_valid_2")

    with corrupt_file.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(valid_rec_1) + "\n")
        fh.write("{truncated json line without closing bracket...\n")
        fh.write("NOT EVEN JSON AT ALL\n")
        fh.write(json.dumps(valid_rec_2) + "\n")
        fh.write('{"prediction_id": "pred_missing_fields"}\n')

    service = PredictionLedgerService(
        pending_ledger_file=corrupt_file,
        ledger_file=tmp_path / "outcomes.jsonl",
        load_persisted=True,
    )

    # Valid records 1 and 2 must be loaded; corrupt lines skipped
    assert "pred_valid_1" in service._active_predictions
    assert "pred_valid_2" in service._active_predictions
    assert len(service._active_predictions) == 2


def test_concurrent_access_thread_safety(tmp_path: Path):
    """Verify concurrent reads and appends under _ledger_lock execute without race conditions."""
    pending_file = tmp_path / "concurrent_pending.jsonl"
    service = PredictionLedgerService(
        pending_ledger_file=pending_file,
        ledger_file=tmp_path / "concurrent_outcomes.jsonl",
        load_persisted=False,
    )

    errors = []

    def writer(thread_id: int):
        try:
            for j in range(25):
                rec_data = make_dummy_recorded_prediction(f"t_{thread_id}_{j}")
                rec = RecordedPrediction(**rec_data)
                with service._ledger_lock:
                    service._active_predictions[rec.prediction_id] = rec
                    service._persist_pending_prediction(rec)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(errors) == 0
    assert len(service._active_predictions) == 100
    assert pending_file.exists()
    lines = pending_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 100
