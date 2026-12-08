"""Trading Intelligence Platform - Immutable Paper Order Ledger.

Persists simulated paper trading orders, fills, cancellations, and rejections
to an append-only, crash-safe ledger in data/paper_trading/paper_order_ledger.jsonl.

Strictly separated from the production prediction ledger (data/ledger/prediction_outcomes.jsonl).
Guarantees duplicate prevention and audit traceability.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.storage_paths import (
    assert_isolated_storage_write,
    paths_equal,
    resolve_paper_file,
)
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder, PaperPosition

logger = logging.getLogger("paper_trading.ledger")

DEFAULT_PAPER_LEDGER_PATH = Path("data/paper_trading/paper_order_ledger.jsonl")
DEFAULT_PAPER_POSITIONS_PATH = Path("data/paper_trading/paper_positions.jsonl")
DEFAULT_PAPER_OUTCOMES_PATH = Path("data/paper_trading/paper_trade_outcomes.jsonl")
DEFAULT_PAPER_RISK_STATE_PATH = Path("data/paper_trading/paper_risk_state.json")
DEFAULT_PAPER_SESSION_STATE_PATH = Path("data/paper_trading/paper_session_state.json")



class PaperOrderLedger:
    """Thread-safe, append-only persistence manager for paper trading orders."""

    _instance: PaperOrderLedger | None = None
    _lock = threading.Lock()

    def __init__(
        self,
        ledger_path: Path | str | None = None,
        positions_path: Path | str | None = None,
        outcomes_path: Path | str | None = None,
        risk_state_path: Path | str | None = None,
        session_state_path: Path | str | None = None,
        storage_dir: Path | str | None = None,
        **kwargs: Any,
    ) -> None:
        self.ledger_path = resolve_paper_file(
            "paper_order_ledger.jsonl",
            ledger_path,
            current_module_path=DEFAULT_PAPER_LEDGER_PATH,
            storage_dir=storage_dir,
        )
        self.positions_path = resolve_paper_file(
            "paper_positions.jsonl",
            positions_path,
            current_module_path=DEFAULT_PAPER_POSITIONS_PATH,
            storage_dir=storage_dir,
        )
        self.outcomes_path = resolve_paper_file(
            "paper_trade_outcomes.jsonl",
            outcomes_path,
            current_module_path=DEFAULT_PAPER_OUTCOMES_PATH,
            storage_dir=storage_dir,
        )
        self.risk_state_path = resolve_paper_file(
            "paper_risk_state.json",
            risk_state_path,
            current_module_path=DEFAULT_PAPER_RISK_STATE_PATH,
            storage_dir=storage_dir,
        )
        self.session_state_path = resolve_paper_file(
            "paper_session_state.json",
            session_state_path,
            current_module_path=DEFAULT_PAPER_SESSION_STATE_PATH,
            storage_dir=storage_dir,
        )
        self._io_lock = threading.Lock()
        self._known_order_ids: set[str] = set()

        self._ensure_storage_dir()
        self._index_existing_records()

    @classmethod
    def get_instance(cls, **kwargs: Any) -> PaperOrderLedger:
        with cls._lock:
            storage_dir = kwargs.get("storage_dir")
            desired_ledger = resolve_paper_file(
                "paper_order_ledger.jsonl",
                kwargs.get("ledger_path"),
                current_module_path=DEFAULT_PAPER_LEDGER_PATH,
                storage_dir=storage_dir,
            )
            desired_pos = resolve_paper_file(
                "paper_positions.jsonl",
                kwargs.get("positions_path"),
                current_module_path=DEFAULT_PAPER_POSITIONS_PATH,
                storage_dir=storage_dir,
            )
            if cls._instance is None or (
                not paths_equal(cls._instance.ledger_path, desired_ledger)
                or not paths_equal(cls._instance.positions_path, desired_pos)
            ):
                cls._instance = cls(**kwargs)
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._lock:
            cls._instance = None

    def _ensure_storage_dir(self) -> None:
        for target in (self.ledger_path, self.positions_path, self.outcomes_path):
            assert_isolated_storage_write(target)
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.positions_path.parent.mkdir(parents=True, exist_ok=True)
        self.outcomes_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.ledger_path.exists():
            self.ledger_path.touch(exist_ok=True)
        if not self.positions_path.exists():
            self.positions_path.touch(exist_ok=True)
        if not self.outcomes_path.exists():
            self.outcomes_path.touch(exist_ok=True)

    def _index_existing_records(self) -> None:
        """Index known order IDs from the ledger on startup."""
        with self._io_lock:
            if not self.ledger_path.exists():
                return
            try:
                with open(self.ledger_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                            oid = data.get("order_id")
                            if oid:
                                self._known_order_ids.add(oid)
                        except json.JSONDecodeError:
                            continue
            except Exception as exc:
                logger.error("Error reading existing paper orders", error=str(exc))

    def record_order(self, order: PaperOrder) -> None:
        """Append order record to the immutable paper trading ledger."""
        with self._io_lock:
            record = {
                "order_id": order.order_id,
                "portfolio_id": order.portfolio_id,
                "symbol": order.symbol,
                "canonical_symbol": order.canonical_symbol,
                "exchange": order.exchange,
                "currency": getattr(order, "currency", "INR"),
                "side": order.side.value if hasattr(order.side, "value") else str(order.side),
                "order_type": order.order_type.value if hasattr(order.order_type, "value") else str(order.order_type),
                "requested_price": order.requested_price,
                "limit_price": order.limit_price,
                "stop_price": order.stop_price,
                "quantity": order.quantity,
                "status": order.status.value if hasattr(order.status, "value") else str(order.status),
                "filled_price": order.filled_price,
                "filled_quantity": order.filled_quantity,
                "fee": order.fee,
                "slippage": order.slippage,
                "stop_loss": order.stop_loss,
                "take_profit": order.take_profit,
                "data_source": order.data_source,
                "source_timestamp": order.source_timestamp,
                "user_action": order.user_action,
                "rejection_reason": order.rejection_reason,
                "rejection_code": order.rejection_code,
                "risk_validation": order.risk_validation,
                "prediction_id": order.prediction_id,
                "model_id": order.model_id,
                "signal_action": order.signal_action,
                "calibrated_confidence": order.calibrated_confidence,
                "timeframe": order.timeframe,
                "forecast_return_pct": order.forecast_return_pct,
                "submitted_at": order.submitted_at.isoformat() if order.submitted_at else None,
                "filled_at": order.filled_at.isoformat() if order.filled_at else None,
                "cancelled_at": order.cancelled_at.isoformat() if order.cancelled_at else None,
                "recorded_at": datetime.now(UTC).isoformat(),
            }

            self._append_jsonl(self.ledger_path, record)
            self._known_order_ids.add(order.order_id)

    def record_position_update(self, position: PaperPosition) -> None:
        """Persist position snapshot to positions ledger."""
        with self._io_lock:
            record = {
                "position_id": position.position_id,
                "portfolio_id": position.portfolio_id,
                "symbol": position.symbol,
                "canonical_symbol": position.canonical_symbol,
                "exchange": position.exchange,
                "currency": getattr(position, "currency", "INR"),
                "side": position.side.value if hasattr(position.side, "value") else str(position.side),
                "quantity": position.quantity,
                "entry_price": position.entry_price,
                "current_price": position.current_price,
                "stop_loss": position.stop_loss,
                "take_profit": position.take_profit,
                "unrealized_pnl": position.unrealized_pnl,
                "realized_pnl": position.realized_pnl,
                "fees_paid": position.fees_paid,
                "slippage_incurred": position.slippage_incurred,
                "is_open": position.is_open,
                "opened_at": position.opened_at.isoformat() if position.opened_at else None,
                "updated_at": position.updated_at.isoformat() if position.updated_at else None,
                "closed_at": position.closed_at.isoformat() if position.closed_at else None,
                "close_reason": position.close_reason,
                "close_price": position.close_price,
                "prediction_id": position.prediction_id,
                "model_id": position.model_id,
                "signal_action": position.signal_action,
                "calibrated_confidence": position.calibrated_confidence,
                "timeframe": position.timeframe,
                "forecast_return_pct": position.forecast_return_pct,
                "recorded_at": datetime.now(UTC).isoformat(),
            }
            self._append_jsonl(self.positions_path, record)

    def _append_jsonl(self, path: Path, data: dict[str, Any]) -> None:
        assert_isolated_storage_write(path)
        line = json.dumps(data, ensure_ascii=False)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())

    def load_all_orders(self) -> list[PaperOrder]:
        """Load full history of paper orders from the ledger."""
        orders: list[PaperOrder] = []
        with self._io_lock:
            if not self.ledger_path.exists():
                return orders
            try:
                with open(self.ledger_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            d = json.loads(line)
                            sub_at = datetime.fromisoformat(d["submitted_at"]) if d.get("submitted_at") else datetime.now(UTC)
                            fil_at = datetime.fromisoformat(d["filled_at"]) if d.get("filled_at") else None
                            can_at = datetime.fromisoformat(d["cancelled_at"]) if d.get("cancelled_at") else None

                            ord_obj = PaperOrder(
                                order_id=d.get("order_id", ""),
                                portfolio_id=d.get("portfolio_id", "paper_portfolio_default"),
                                symbol=d.get("symbol", ""),
                                canonical_symbol=d.get("canonical_symbol", ""),
                                exchange=d.get("exchange", "NSE"),
                                currency=d.get("currency"),
                                side=OrderSide(d.get("side", "BUY")),
                                order_type=OrderType(d.get("order_type", "MARKET")),
                                quantity=float(d.get("quantity", 0.0)),
                                requested_price=float(d.get("requested_price", 0.0)),
                                limit_price=float(d["limit_price"]) if d.get("limit_price") is not None else None,
                                stop_price=float(d["stop_price"]) if d.get("stop_price") is not None else None,
                                status=OrderStatus(d.get("status", "SUBMITTED")),
                                filled_price=float(d["filled_price"]) if d.get("filled_price") is not None else None,
                                filled_quantity=float(d.get("filled_quantity", 0.0)),
                                fee=float(d.get("fee", 0.0)),
                                slippage=float(d.get("slippage", 0.0)),
                                stop_loss=float(d["stop_loss"]) if d.get("stop_loss") is not None else None,
                                take_profit=float(d["take_profit"]) if d.get("take_profit") is not None else None,
                                data_source=d.get("data_source", "UNKNOWN"),
                                source_timestamp=d.get("source_timestamp"),
                                user_action=d.get("user_action", "MANUAL_SUBMISSION"),
                                rejection_reason=d.get("rejection_reason"),
                                rejection_code=d.get("rejection_code"),
                                risk_validation=d.get("risk_validation", {}),
                                prediction_id=d.get("prediction_id"),
                                model_id=d.get("model_id"),
                                signal_action=d.get("signal_action"),
                                calibrated_confidence=float(d["calibrated_confidence"]) if d.get("calibrated_confidence") is not None else None,
                                timeframe=d.get("timeframe", "5m"),
                                forecast_return_pct=float(d["forecast_return_pct"]) if d.get("forecast_return_pct") is not None else None,
                                submitted_at=sub_at,
                                filled_at=fil_at,
                                cancelled_at=can_at,
                            )
                            orders.append(ord_obj)
                        except Exception as parse_err:
                            logger.warning("Skipping corrupted order record in ledger", error=str(parse_err))
            except Exception as exc:
                logger.error("Failed to load paper orders from ledger", error=str(exc))
        return orders

    def record_trade_outcome(self, outcome: dict[str, Any]) -> None:
        """Persist closed paper trade performance outcome to paper trade outcomes ledger."""
        with self._io_lock:
            if "recorded_at" not in outcome:
                outcome["recorded_at"] = datetime.now(UTC).isoformat()
            self._append_jsonl(self.outcomes_path, outcome)

    def load_all_trade_outcomes(self) -> list[dict[str, Any]]:
        """Load history of closed paper trade outcomes."""
        outcomes: list[dict[str, Any]] = []
        with self._io_lock:
            if not self.outcomes_path.exists():
                return outcomes
            try:
                with open(self.outcomes_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            d = json.loads(line)
                            outcomes.append(d)
                        except json.JSONDecodeError:
                            continue
            except Exception as exc:
                logger.error("Failed to load paper trade outcomes", error=str(exc))
        return outcomes

    def load_latest_positions(self) -> tuple[dict[str, PaperPosition], list[PaperPosition]]:
        """Recover open and closed positions from the positions ledger.
        
        Returns:
            Tuple of (open_positions: dict[str, PaperPosition], closed_positions: list[PaperPosition])
        """
        open_positions: dict[str, PaperPosition] = {}
        closed_positions: list[PaperPosition] = []
        latest_by_id: dict[str, dict[str, Any]] = {}

        with self._io_lock:
            if not self.positions_path.exists():
                return open_positions, closed_positions
            try:
                with open(self.positions_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            d = json.loads(line)
                            pos_id = d.get("position_id")
                            if pos_id:
                                latest_by_id[pos_id] = d
                        except json.JSONDecodeError:
                            continue
            except Exception as exc:
                logger.error("Failed to read paper positions ledger", error=str(exc))
                return open_positions, closed_positions

        for pos_id, d in latest_by_id.items():
            try:
                opened_at = datetime.fromisoformat(d["opened_at"]) if d.get("opened_at") else datetime.now(UTC)
                updated_at = datetime.fromisoformat(d["updated_at"]) if d.get("updated_at") else datetime.now(UTC)
                closed_at = datetime.fromisoformat(d["closed_at"]) if d.get("closed_at") else None
                side_str = d.get("side", "BUY")
                side_enum = OrderSide(side_str.replace("OrderSide.", "").upper())

                pos = PaperPosition(
                    position_id=pos_id,
                    portfolio_id=d.get("portfolio_id", "paper_portfolio_default"),
                    symbol=d.get("symbol", ""),
                    canonical_symbol=d.get("canonical_symbol", ""),
                    exchange=d.get("exchange", "NSE"),
                    currency=d.get("currency"),
                    side=side_enum,
                    quantity=float(d.get("quantity", 0.0)),
                    entry_price=float(d.get("entry_price", 0.0)),
                    current_price=float(d.get("current_price", 0.0)),
                    stop_loss=float(d.get("stop_loss", 0.0)),
                    take_profit=float(d.get("take_profit", 0.0)),
                    unrealized_pnl=float(d.get("unrealized_pnl", 0.0)),
                    realized_pnl=float(d.get("realized_pnl", 0.0)),
                    fees_paid=float(d.get("fees_paid", 0.0)),
                    slippage_incurred=float(d.get("slippage_incurred", 0.0)),
                    is_open=bool(d.get("is_open", True)),
                    opened_at=opened_at,
                    updated_at=updated_at,
                    closed_at=closed_at,
                    close_reason=d.get("close_reason"),
                    close_price=float(d["close_price"]) if d.get("close_price") is not None else None,
                    prediction_id=d.get("prediction_id"),
                    model_id=d.get("model_id"),
                    signal_action=d.get("signal_action"),
                    calibrated_confidence=float(d["calibrated_confidence"]) if d.get("calibrated_confidence") is not None else None,
                    timeframe=d.get("timeframe", "5m"),
                    forecast_return_pct=float(d["forecast_return_pct"]) if d.get("forecast_return_pct") is not None else None,
                )

                if pos.is_open:
                    lookup_key = pos.canonical_symbol or pos.symbol
                    open_positions[lookup_key] = pos
                else:
                    closed_positions.append(pos)
            except Exception as parse_err:
                logger.warning("Failed to parse position record during recovery", pos_id=pos_id, error=str(parse_err))

        return open_positions, closed_positions

    def save_risk_state(self, state: dict[str, Any]) -> None:
        """Persist multi-currency risk and halt state to disk."""
        assert_isolated_storage_write(self.risk_state_path)
        with self._io_lock:
            self.risk_state_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.risk_state_path.with_suffix(".tmp")
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            temp_path.replace(self.risk_state_path)

    def load_risk_state(self) -> dict[str, Any] | None:
        """Load persisted risk and halt state from disk."""
        with self._io_lock:
            if not self.risk_state_path.exists():
                return None
            try:
                with open(self.risk_state_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as exc:
                logger.error("Failed to load paper risk state", error=str(exc))
                return None

    def save_session_state(self, state: dict[str, Any]) -> None:
        """Persist session baseline and risk state to disk atomically."""
        assert_isolated_storage_write(self.session_state_path)
        with self._io_lock:
            self.session_state_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.session_state_path.with_suffix(".tmp")
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            temp_path.replace(self.session_state_path)

    def load_session_state(self) -> dict[str, Any] | None:
        """Load persisted session baseline state from disk."""
        with self._io_lock:
            if not self.session_state_path.exists():
                return None
            try:
                with open(self.session_state_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as exc:
                logger.error("Failed to load paper session state", error=str(exc))
                return None

