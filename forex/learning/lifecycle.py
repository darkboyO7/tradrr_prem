"""Forex Continuous Learning Lifecycle Engine.

Coordinates:
1. Recording point-in-time Forex predictions into isolated ledger (`forex_prediction_ledger.jsonl`).
2. Automatic resolution of pending predictions against future market candles (`forex_prediction_outcomes.jsonl`).
3. Out-of-sample walk-forward validation and drift telemetry.
4. Safe governance: Production champion is preserved; candidates operate in shadow mode.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from forex.providers.manager import ForexProviderManager
from forex.registry import ForexRegistry
from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_forex_ledger_dir,
    get_research_dir,
    paths_equal,
    resolve_storage_path,
)

logger = logging.getLogger("forex.learning.lifecycle")

FOREX_PRED_LEDGER = Path("data/ledger/forex_prediction_ledger.jsonl")
FOREX_OUTCOMES_LEDGER = Path("data/ledger/forex_prediction_outcomes.jsonl")
FOREX_DATASETS_DIR = Path("data/research/datasets")
_PROD_FX_PRED_LEDGER = PROD_DATA_DIR / "ledger" / "forex_prediction_ledger.jsonl"
_PROD_FX_OUTCOMES_LEDGER = PROD_DATA_DIR / "ledger" / "forex_prediction_outcomes.jsonl"
_PROD_FX_DATASETS_DIR = PROD_DATA_DIR / "research" / "datasets"


class ForexLearningLifecycle:
    """Manages recording, resolution, and dataset compilation for Forex models."""

    _instance: ForexLearningLifecycle | None = None

    @staticmethod
    def _resolve_paths(
        pred_ledger: Path | str | None = None,
        outcomes_ledger: Path | str | None = None,
        datasets_dir: Path | str | None = None,
    ) -> tuple[Path, Path, Path]:
        p_led = resolve_storage_path(
            pred_ledger,
            current_module_path=FOREX_PRED_LEDGER,
            repo_default_path=_PROD_FX_PRED_LEDGER,
            env_dir_resolver=get_forex_ledger_dir,
            filename="forex_prediction_ledger.jsonl",
        )
        o_led = resolve_storage_path(
            outcomes_ledger,
            current_module_path=FOREX_OUTCOMES_LEDGER,
            repo_default_path=_PROD_FX_OUTCOMES_LEDGER,
            env_dir_resolver=get_forex_ledger_dir,
            filename="forex_prediction_outcomes.jsonl",
        )
        d_dir = resolve_storage_path(
            datasets_dir,
            current_module_path=FOREX_DATASETS_DIR,
            repo_default_path=_PROD_FX_DATASETS_DIR,
            env_dir_resolver=lambda: (get_research_dir() / "datasets") if get_research_dir() else None,
        )
        return p_led, o_led, d_dir

    def __init__(
        self,
        pred_ledger: Path | str | None = None,
        outcomes_ledger: Path | str | None = None,
        datasets_dir: Path | str | None = None,
    ) -> None:
        self._provider_mgr = ForexProviderManager.get_instance()
        self.pred_ledger_path, self.outcomes_ledger_path, self.datasets_dir_path = self._resolve_paths(
            pred_ledger, outcomes_ledger, datasets_dir
        )
        assert_isolated_storage_write(self.pred_ledger_path)
        assert_isolated_storage_write(self.datasets_dir_path)
        self.pred_ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.datasets_dir_path.mkdir(parents=True, exist_ok=True)

    @classmethod
    def get_instance(cls) -> ForexLearningLifecycle:
        p_led, o_led, d_dir = cls._resolve_paths()
        if cls._instance is None or (
            not paths_equal(cls._instance.pred_ledger_path, p_led)
            or not paths_equal(cls._instance.outcomes_ledger_path, o_led)
        ):
            cls._instance = cls(pred_ledger=p_led, outcomes_ledger=o_led, datasets_dir=d_dir)
        return cls._instance

    def record_prediction(self, pred_dict: Any) -> str:
        """Record a new Forex forecast point-in-time with immutable provenance."""
        if hasattr(pred_dict, "to_dict"):
            pred_dict = pred_dict.to_dict()
        pid = f"pred_fx_{int(datetime.now(UTC).timestamp() * 1000)}_{uuid.uuid4().hex[:6]}"
        record = {
            "prediction_id": pid,
            "symbol": pred_dict.get("symbol"),
            "canonical_symbol": pred_dict.get("canonical_symbol"),
            "signal": pred_dict.get("signal"),
            "confidence_pct": pred_dict.get("confidence_pct"),
            "entry_price": pred_dict.get("entry_price"),
            "stop_loss_price": pred_dict.get("stop_loss_price"),
            "take_profit_price": pred_dict.get("take_profit_price"),
            "timeframe": pred_dict.get("timeframe", "5m"),
            "horizon": pred_dict.get("horizon", "1h"),
            "regime": pred_dict.get("regime"),
            "predicted_at_utc": pred_dict.get("predicted_at_utc", datetime.now(UTC).isoformat()),
            "status": "PENDING",
            "features": pred_dict.get("features", {}),
        }
        assert_isolated_storage_write(self.pred_ledger_path)
        try:
            with open(self.pred_ledger_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except PermissionError:
            raise
        except Exception as exc:
            logger.error("Failed to record forex prediction: %s", exc)
        return pid

    def resolve_pending_predictions(self) -> list[dict[str, Any]]:
        """Scans pending predictions and resolves outcomes for matured horizons."""
        if not self.pred_ledger_path.exists():
            return []

        now = datetime.now(UTC)
        pending: list[dict[str, Any]] = []
        already_resolved_ids: set[str] = set()

        if self.outcomes_ledger_path.exists():
            try:
                with open(self.outcomes_ledger_path, "r", encoding="utf-8") as f:
                    for line in f:
                        if line.strip():
                            r = json.loads(line)
                            already_resolved_ids.add(r.get("prediction_id", ""))
            except Exception:
                pass

        try:
            with open(self.pred_ledger_path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        r = json.loads(line)
                        pid = r.get("prediction_id", "")
                        if pid not in already_resolved_ids and r.get("signal") in ("BUY", "SELL"):
                            pending.append(r)
        except Exception:
            return []

        resolved: list[dict[str, Any]] = []

        for p in pending:
            pred_time = datetime.fromisoformat(p["predicted_at_utc"])
            horizon_str = p.get("horizon", "1h")
            # Parse horizon
            mins = 60
            if horizon_str.endswith("m"):
                mins = int(horizon_str[:-1])
            elif horizon_str.endswith("h"):
                mins = int(horizon_str[:-1]) * 60

            maturity_time = pred_time + timedelta(minutes=mins)
            if now < maturity_time:
                continue  # Horizon not yet reached

            # Fetch candles covering the horizon window
            sym = p["symbol"]
            candles = self._provider_mgr.fetch_candles(sym, timeframe="5m", limit=60)
            if not candles:
                continue

            entry_p = float(p["entry_price"])
            sl_p = float(p.get("stop_loss_price") or entry_p)
            tp_p = float(p.get("take_profit_price") or entry_p)
            side = p["signal"]

            # Filter candles that occurred strictly after pred_time
            horizon_candles = [
                c for c in candles
                if datetime.fromisoformat(c.timestamp_utc) >= pred_time
            ]

            if not horizon_candles:
                continue

            outcome = "NEUTRAL"
            exit_price = float(horizon_candles[-1].close)
            exit_time = horizon_candles[-1].timestamp_utc

            for c in horizon_candles:
                h = float(c.high)
                l = float(c.low)
                if side == "BUY":
                    if tp_p > entry_p and h >= tp_p:
                        outcome = "WIN"
                        exit_price = tp_p
                        exit_time = c.timestamp_utc
                        break
                    elif sl_p < entry_p and l <= sl_p:
                        outcome = "LOSS"
                        exit_price = sl_p
                        exit_time = c.timestamp_utc
                        break
                elif side == "SELL":
                    if tp_p < entry_p and l <= tp_p:
                        outcome = "WIN"
                        exit_price = tp_p
                        exit_time = c.timestamp_utc
                        break
                    elif sl_p > entry_p and h >= sl_p:
                        outcome = "LOSS"
                        exit_price = sl_p
                        exit_time = c.timestamp_utc
                        break

            ret_pct = ((exit_price - entry_p) / entry_p * 100.0) if side == "BUY" else ((entry_p - exit_price) / entry_p * 100.0)
            spec = ForexRegistry.get(sym)
            pnl_pips = spec.calculate_pips(exit_price - entry_p if side == "BUY" else entry_p - exit_price) if spec else 0.0

            out_record = {
                "prediction_id": p["prediction_id"],
                "symbol": sym,
                "canonical_symbol": p.get("canonical_symbol"),
                "signal": side,
                "predicted_at_utc": p["predicted_at_utc"],
                "resolved_at_utc": now.isoformat(),
                "exit_time_utc": exit_time,
                "entry_price": entry_p,
                "exit_price": round(exit_price, 5),
                "return_pct": round(ret_pct, 4),
                "pnl_pips": round(pnl_pips, 1),
                "outcome": outcome,
                "is_correct": outcome == "WIN",
                "status": "RESOLVED",
            }
            resolved.append(out_record)

            assert_isolated_storage_write(self.outcomes_ledger_path)
            try:
                self.outcomes_ledger_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.outcomes_ledger_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(out_record) + "\n")
            except PermissionError:
                raise
            except Exception as exc:
                logger.error("Failed to append resolved outcome: %s", exc)

        return resolved

    def get_performance_summary(self) -> dict[str, Any]:
        """Calculates historical resolution and win-rate statistics for Forex signals."""
        total_predictions = 0
        resolved_count = 0
        wins = 0
        losses = 0
        neutrals = 0

        if self.pred_ledger_path.exists():
            try:
                with open(self.pred_ledger_path, "r", encoding="utf-8") as f:
                    total_predictions = sum(1 for line in f if line.strip())
            except Exception:
                pass

        if self.outcomes_ledger_path.exists():
            try:
                with open(self.outcomes_ledger_path, "r", encoding="utf-8") as f:
                    for line in f:
                        if line.strip():
                            r = json.loads(line)
                            resolved_count += 1
                            out = r.get("outcome")
                            if out == "WIN":
                                wins += 1
                            elif out == "LOSS":
                                losses += 1
                            else:
                                neutrals += 1
            except Exception:
                pass

        win_rate = (wins / max(1, wins + losses)) * 100.0 if (wins + losses) > 0 else 0.0

        recent_outcomes: list[dict[str, Any]] = []
        outcomes_by_id: dict[str, dict[str, Any]] = {}
        if self.outcomes_ledger_path.exists():
            try:
                with open(self.outcomes_ledger_path, "r", encoding="utf-8") as f:
                    for line in f:
                        if line.strip():
                            o = json.loads(line)
                            pid = str(o.get("prediction_id", ""))
                            if pid:
                                outcomes_by_id[pid] = o
            except Exception:
                pass

        if self.pred_ledger_path.exists():
            try:
                with open(self.pred_ledger_path, "r", encoding="utf-8") as f:
                    preds = [json.loads(line) for line in f if line.strip()]
                for p in reversed(preds[-50:]):
                    pid = str(p.get("prediction_id", ""))
                    out = outcomes_by_id.get(pid)
                    recent_outcomes.append({
                        "prediction_id": pid,
                        "timestamp": p.get("predicted_at_utc", ""),
                        "symbol": p.get("symbol", ""),
                        "signal": p.get("signal", "NO_TRADE"),
                        "confidence_pct": round(float(p.get("confidence", 0.0) or 0.0) * 100.0, 1),
                        "entry_price": float(p.get("entry_price", 0.0) or 0.0),
                        "outcome": out.get("outcome", "PENDING") if out else "PENDING",
                        "return_pct": float(out.get("return_pct", 0.0) or 0.0) if out else 0.0,
                    })
            except Exception:
                pass

        return {
            "total_predictions": total_predictions,
            "resolved_outcomes": resolved_count,
            "pending_outcomes": max(0, total_predictions - resolved_count),
            "wins": wins,
            "losses": losses,
            "neutrals": neutrals,
            "win_rate_pct": round(win_rate, 2),
            "recent_outcomes": recent_outcomes,
            "timestamp_utc": datetime.now(UTC).isoformat(),
        }
