"""Trading Intelligence Platform - Algorithmic Execution Engine (TWAP / VWAP).

Implements institutional slicing algorithms:
- Time-Weighted Average Price (TWAP) with Gaussian/uniform time jitter and size randomization.
- Volume-Weighted Average Price (VWAP) weighted by intra-day volume curves.
- Execution Quality Benchmarking (Arrival Price Implementation Shortfall & Market VWAP tracking error).
"""

import asyncio
from datetime import datetime, timezone
from enum import Enum
import inspect
import math
from typing import Any, Dict, List, Optional, Union
import uuid
import numpy as np
from pydantic import BaseModel, Field

from core.logging import get_logger
from execution.base import BaseExecutionClient
from execution.volume_profile import IntradayVolumeProfile, VolumeProfiler

logger = get_logger("algo_engine")


class AlgoOrderType(str, Enum):
    """Institutional execution algorithm types."""

    TWAP = "TWAP"  # Time-Weighted Average Price
    VWAP = "VWAP"  # Volume-Weighted Average Price
    POV = "POV"    # Percentage of Volume participation


class AlgoSliceSchedule(BaseModel):
    """Individual planned execution slice within an algorithmic order."""

    slice_index: int
    time_offset_seconds: float
    quantity: float
    limit_price: Optional[float] = None
    executed: bool = False
    executed_price: Optional[float] = None
    executed_quantity: Optional[float] = None
    execution_fee: Optional[float] = None
    child_order_id: Optional[str] = None
    status: str = "PENDING"
    error_reason: Optional[str] = None


class AlgoExecutionPlan(BaseModel):
    """Execution schedule for a sliced parent order."""

    algo_id: str = Field(default_factory=lambda: f"alg_{uuid.uuid4().hex[:8]}")
    algo_type: AlgoOrderType
    symbol: str
    side: str  # BUY or SELL
    parent_quantity: float
    duration_seconds: float
    arrival_price: float
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    slices: List[AlgoSliceSchedule] = []


class AlgoExecutionReport(BaseModel):
    """Post-trade execution quality audit and implementation shortfall benchmark."""

    algo_id: str
    symbol: str
    side: str
    status: str
    parent_quantity: float
    filled_quantity: float
    arrival_price: float
    realized_vwap: float
    market_vwap: float
    arrival_slippage_bps: float = Field(
        description="Execution drag vs Arrival Price (positive value indicates adverse slippage)"
    )
    market_vwap_slippage_bps: float = Field(
        description="Tracking error vs Market VWAP benchmark"
    )
    total_fees_paid: float
    slices_executed_count: int
    slices_total_count: int
    slices_rejected_count: int = 0
    slices_failed_count: int = 0
    slices_unreconciled_count: int = 0
    reconciliation_required: bool = False
    duplicate_suppressed: bool = False
    errors: List[str] = Field(default_factory=list)


class AlgoEngine:
    """Institutional TWAP / VWAP execution schedule generator and dispatcher."""

    def __init__(self, volume_profiler: Optional[VolumeProfiler] = None) -> None:
        self.profiler = volume_profiler or VolumeProfiler()
        self._executed_reports: Dict[str, AlgoExecutionReport] = {}
        self._active_algo_ids: set[str] = set()

    def create_twap_plan(
        self,
        symbol: str,
        side: str,
        quantity: float,
        duration_minutes: float,
        num_slices: int = 10,
        arrival_price: float = 65000.0,
        time_jitter_pct: float = 0.15,
        size_jitter_pct: float = 0.10,
        random_seed: int = 42,
    ) -> AlgoExecutionPlan:
        """Create a randomized TWAP schedule to prevent predatory front-running."""
        if quantity <= 0:
            raise ValueError(f"Quantity must be positive, got {quantity}")
        if duration_minutes <= 0:
            raise ValueError(f"Duration must be positive, got {duration_minutes}")
        if num_slices <= 0:
            raise ValueError(f"num_slices must be > 0, got {num_slices}")

        side = side.upper()
        rng = np.random.default_rng(random_seed)
        total_duration_sec = duration_minutes * 60.0
        interval_sec = total_duration_sec / num_slices

        # Base slice size
        base_slice_qty = quantity / num_slices
        # Size randomization
        size_noises = rng.uniform(-size_jitter_pct, size_jitter_pct, size=num_slices)
        raw_slice_sizes = base_slice_qty * (1.0 + size_noises)
        # Normalize sum of slice sizes to match exact parent quantity
        slice_sizes = raw_slice_sizes * (quantity / raw_slice_sizes.sum())

        slices: List[AlgoSliceSchedule] = []
        for i in range(num_slices):
            base_time = i * interval_sec
            # Time jitter (except first slice which starts immediately at t=0)
            if i == 0:
                time_offset = 0.0
            else:
                jitter = rng.uniform(-time_jitter_pct * interval_sec, time_jitter_pct * interval_sec)
                time_offset = max(base_time + jitter, (i - 0.5) * interval_sec)

            slices.append(
                AlgoSliceSchedule(
                    slice_index=i,
                    time_offset_seconds=round(float(time_offset), 2),
                    quantity=round(float(slice_sizes[i]), 6),
                )
            )

        # Fix minor rounding residual on final slice
        diff = round(quantity - sum(s.quantity for s in slices), 6)
        if diff != 0:
            slices[-1].quantity = round(slices[-1].quantity + diff, 6)

        return AlgoExecutionPlan(
            algo_type=AlgoOrderType.TWAP,
            symbol=symbol.upper(),
            side=side,
            parent_quantity=quantity,
            duration_seconds=total_duration_sec,
            arrival_price=arrival_price,
            slices=slices,
        )

    def create_vwap_plan(
        self,
        symbol: str,
        side: str,
        quantity: float,
        duration_minutes: float,
        num_slices: int = 12,
        arrival_price: float = 65000.0,
        volume_profile: Optional[IntradayVolumeProfile] = None,
        size_jitter_pct: float = 0.05,
        random_seed: int = 42,
    ) -> AlgoExecutionPlan:
        """Create a volume-weighted VWAP execution schedule based on expected intraday volume."""
        if quantity <= 0:
            raise ValueError(f"Quantity must be positive, got {quantity}")
        if duration_minutes <= 0:
            raise ValueError(f"Duration must be positive, got {duration_minutes}")
        if num_slices <= 0:
            raise ValueError(f"num_slices must be > 0, got {num_slices}")

        side = side.upper()
        rng = np.random.default_rng(random_seed)
        total_duration_sec = duration_minutes * 60.0
        interval_sec = total_duration_sec / num_slices

        profile = volume_profile or self.profiler.get_canonical_profile(symbol)
        now = datetime.now(timezone.utc)
        duration_hours = max(duration_minutes / 60.0, 0.1)

        weights = self.profiler.get_slice_fractions_for_window(
            profile=profile,
            start_time=now,
            duration_hours=duration_hours,
            num_slices=num_slices,
        )

        raw_quantities = np.array(weights) * quantity
        if size_jitter_pct > 0:
            noises = rng.uniform(-size_jitter_pct, size_jitter_pct, size=num_slices)
            raw_quantities = raw_quantities * (1.0 + noises)
            raw_quantities = raw_quantities * (quantity / raw_quantities.sum())

        slices: List[AlgoSliceSchedule] = []
        for i in range(num_slices):
            time_offset = i * interval_sec
            slices.append(
                AlgoSliceSchedule(
                    slice_index=i,
                    time_offset_seconds=round(float(time_offset), 2),
                    quantity=round(float(raw_quantities[i]), 6),
                )
            )

        # Fix minor rounding on final slice
        diff = round(quantity - sum(s.quantity for s in slices), 6)
        if diff != 0:
            slices[-1].quantity = round(slices[-1].quantity + diff, 6)

        return AlgoExecutionPlan(
            algo_type=AlgoOrderType.VWAP,
            symbol=symbol.upper(),
            side=side,
            parent_quantity=quantity,
            duration_seconds=total_duration_sec,
            arrival_price=arrival_price,
            slices=slices,
        )

    async def execute_algo_plan(
        self,
        plan: AlgoExecutionPlan,
        client: BaseExecutionClient,
        simulated_prices: Optional[List[float]] = None,
        fast_simulation: bool = True,
        risk_tokens: Optional[Union[List[Any], Dict[int, Any]]] = None,
        slice_timeout_seconds: Optional[float] = 10.0,
    ) -> AlgoExecutionReport:
        """Dispatch child order slices with strict fill accounting, reconciliation & duplicate suppression."""
        from core.tokens import is_quarantined_symbol

        # 1. Duplicate / In-Flight algo_id Protection
        if plan.algo_id in self._active_algo_ids:
            return AlgoExecutionReport(
                algo_id=plan.algo_id,
                symbol=plan.symbol,
                side=plan.side,
                status="REJECTED",
                parent_quantity=plan.parent_quantity,
                filled_quantity=0.0,
                arrival_price=plan.arrival_price,
                realized_vwap=0.0,
                market_vwap=plan.arrival_price,
                arrival_slippage_bps=0.0,
                market_vwap_slippage_bps=0.0,
                total_fees_paid=0.0,
                slices_executed_count=0,
                slices_total_count=len(plan.slices),
                slices_rejected_count=len(plan.slices),
                duplicate_suppressed=True,
                errors=[f"Duplicate in-flight execution rejected for algo_id={plan.algo_id}."],
            )
        if plan.algo_id in self._executed_reports:
            prior = self._executed_reports[plan.algo_id]
            return prior.model_copy(update={"duplicate_suppressed": True})

        # 2. Quotex Quarantine Check
        quarantined, q_reason = is_quarantined_symbol(plan.symbol)
        if quarantined:
            report = AlgoExecutionReport(
                algo_id=plan.algo_id,
                symbol=plan.symbol,
                side=plan.side,
                status="REJECTED",
                parent_quantity=plan.parent_quantity,
                filled_quantity=0.0,
                arrival_price=plan.arrival_price,
                realized_vwap=0.0,
                market_vwap=plan.arrival_price,
                arrival_slippage_bps=0.0,
                market_vwap_slippage_bps=0.0,
                total_fees_paid=0.0,
                slices_executed_count=0,
                slices_total_count=len(plan.slices),
                slices_rejected_count=len(plan.slices),
                errors=[f"QUOTEX_EXECUTION_QUARANTINED: {q_reason}"],
            )
            self._executed_reports[plan.algo_id] = report
            return report

        if not plan.slices:
            report = AlgoExecutionReport(
                algo_id=plan.algo_id,
                symbol=plan.symbol,
                side=plan.side,
                status="REJECTED",
                parent_quantity=plan.parent_quantity,
                filled_quantity=0.0,
                arrival_price=plan.arrival_price,
                realized_vwap=0.0,
                market_vwap=plan.arrival_price,
                arrival_slippage_bps=0.0,
                market_vwap_slippage_bps=0.0,
                total_fees_paid=0.0,
                slices_executed_count=0,
                slices_total_count=0,
                errors=["AlgoExecutionPlan has zero child slices."],
            )
            self._executed_reports[plan.algo_id] = report
            return report

        self._active_algo_ids.add(plan.algo_id)
        filled_qty = 0.0
        total_dollars = 0.0
        total_fees = 0.0
        executed_slices = 0
        rejected_slices = 0
        failed_slices = 0
        unreconciled_slices = 0
        errors: List[str] = []

        try:
            place_sig = inspect.signature(client.place_order)
            accepts_risk_token = (
                "risk_token" in place_sig.parameters
                or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in place_sig.parameters.values()
                )
            )
        except (TypeError, ValueError):
            accepts_risk_token = False

        prices = simulated_prices or [plan.arrival_price] * len(plan.slices)
        market_vwap_dollars = 0.0
        market_vwap_vol = 0.0

        try:
            for idx, slc in enumerate(plan.slices):
                fill_price = prices[idx % len(prices)]
                market_vwap_dollars += fill_price * slc.quantity
                market_vwap_vol += slc.quantity

                if not fast_simulation and slc.time_offset_seconds > 0:
                    await asyncio.sleep(0.01)

                child_oid = f"{plan.algo_id}_{slc.slice_index}"
                slc.child_order_id = child_oid

                slice_token: Any | None = None
                if isinstance(risk_tokens, dict):
                    slice_token = risk_tokens.get(slc.slice_index, risk_tokens.get(idx))
                elif isinstance(risk_tokens, list) and idx < len(risk_tokens):
                    slice_token = risk_tokens[idx]

                call_kwargs: Dict[str, Any] = {
                    "symbol": plan.symbol,
                    "side": plan.side,
                    "order_type": "MARKET",
                    "quantity": slc.quantity,
                    "price": fill_price,
                    "client_order_id": child_oid,
                }
                if accepts_risk_token:
                    call_kwargs["risk_token"] = slice_token

                res: Optional[Dict[str, Any]] = None
                had_timeout_or_error = False
                try:
                    coro = client.place_order(**call_kwargs)
                    if slice_timeout_seconds and slice_timeout_seconds > 0:
                        res = await asyncio.wait_for(coro, timeout=slice_timeout_seconds)
                    else:
                        res = await coro
                except asyncio.TimeoutError:
                    had_timeout_or_error = True
                    errors.append(f"Slice {slc.slice_index} timed out after {slice_timeout_seconds}s ({child_oid}).")
                except Exception as exc:
                    had_timeout_or_error = True
                    errors.append(f"Slice {slc.slice_index} error ({child_oid}): {exc}")

                if had_timeout_or_error:
                    reconciled: Optional[Dict[str, Any]] = None
                    try:
                        status_coro = client.get_order_status(child_oid)
                        if slice_timeout_seconds and slice_timeout_seconds > 0:
                            reconciled = await asyncio.wait_for(
                                status_coro, timeout=min(float(slice_timeout_seconds), 5.0)
                            )
                        else:
                            reconciled = await status_coro
                    except Exception as rec_exc:
                        errors.append(f"Slice {slc.slice_index} reconciliation query failed: {rec_exc}")

                    rec_status = str((reconciled or {}).get("status", "UNKNOWN")).strip().upper()
                    if rec_status in ("FILLED", "PARTIALLY_FILLED"):
                        res = reconciled
                    elif rec_status in ("REJECTED", "FAILED", "CANCELLED"):
                        slc.executed = False
                        slc.executed_quantity = 0.0
                        slc.status = rec_status
                        slc.error_reason = errors[-1]
                        if rec_status == "REJECTED":
                            rejected_slices += 1
                        else:
                            failed_slices += 1
                        continue
                    else:
                        slc.executed = False
                        slc.executed_quantity = 0.0
                        slc.status = "UNKNOWN_REQUIRES_RECONCILIATION"
                        slc.error_reason = errors[-1]
                        unreconciled_slices += 1
                        continue

                if not isinstance(res, dict):
                    slc.executed = False
                    slc.executed_quantity = 0.0
                    slc.status = "FAILED"
                    slc.error_reason = f"Malformed non-dict execution response for slice {slc.slice_index}."
                    errors.append(slc.error_reason)
                    failed_slices += 1
                    continue

                child_status = str(res.get("status", "UNKNOWN")).strip().upper()
                slc.status = child_status

                if child_status in ("FILLED", "PARTIALLY_FILLED"):
                    raw_qty = res.get("filled_quantity")
                    if raw_qty is None:
                        raw_qty = res.get("executed_quantity")
                    try:
                        executed_qty = float(raw_qty) if raw_qty is not None else 0.0
                    except (TypeError, ValueError):
                        executed_qty = 0.0

                    if not math.isfinite(executed_qty) or executed_qty <= 0.0:
                        slc.executed = False
                        slc.executed_quantity = 0.0
                        slc.status = "UNKNOWN_REQUIRES_RECONCILIATION"
                        slc.error_reason = (
                            f"Slice {slc.slice_index} reported {child_status} without valid positive fill quantity ({raw_qty!r})."
                        )
                        errors.append(slc.error_reason)
                        unreconciled_slices += 1
                        continue

                    raw_px = res.get("filled_price", res.get("executed_price", res.get("price")))
                    try:
                        realized_price = float(raw_px) if raw_px is not None else float(fill_price)
                    except (TypeError, ValueError):
                        realized_price = float(fill_price)
                    if not math.isfinite(realized_price) or realized_price <= 0.0:
                        realized_price = float(fill_price)

                    try:
                        fee = float(res.get("fee") or 0.0)
                    except (TypeError, ValueError):
                        fee = 0.0
                    if not math.isfinite(fee) or fee < 0.0:
                        fee = 0.0

                    slc.executed = True
                    slc.executed_price = realized_price
                    slc.executed_quantity = executed_qty
                    slc.execution_fee = fee

                    filled_qty += executed_qty
                    total_dollars += executed_qty * realized_price
                    total_fees += fee
                    executed_slices += 1
                    if child_status == "PARTIALLY_FILLED" or executed_qty < slc.quantity * 0.999:
                        reason = str(res.get("reason") or f"Partial slice fill ({executed_qty}/{slc.quantity}).")
                        slc.error_reason = reason
                elif child_status == "REJECTED":
                    slc.executed = False
                    slc.executed_quantity = 0.0
                    slc.error_reason = str(res.get("reason") or res.get("rejection_code") or "Child order rejected.")
                    errors.append(f"Slice {slc.slice_index} REJECTED: {slc.error_reason}")
                    rejected_slices += 1
                elif child_status in ("FAILED", "ERROR", "CANCELLED"):
                    slc.executed = False
                    slc.executed_quantity = 0.0
                    slc.error_reason = str(res.get("reason") or f"Child status {child_status}.")
                    errors.append(f"Slice {slc.slice_index} {child_status}: {slc.error_reason}")
                    failed_slices += 1
                else:
                    slc.executed = False
                    slc.executed_quantity = 0.0
                    slc.error_reason = str(res.get("reason") or f"Ambiguous child status {child_status}.")
                    errors.append(f"Slice {slc.slice_index} ambiguous ({child_status}): {slc.error_reason}")
                    unreconciled_slices += 1
        finally:
            self._active_algo_ids.discard(plan.algo_id)

        realized_vwap = round(total_dollars / filled_qty, 4) if filled_qty > 0 else 0.0
        market_vwap = round(market_vwap_dollars / market_vwap_vol, 4) if market_vwap_vol > 0 else plan.arrival_price

        if filled_qty > 0 and plan.arrival_price > 0 and market_vwap > 0:
            if plan.side == "BUY":
                arrival_slip_bps = ((realized_vwap - plan.arrival_price) / plan.arrival_price) * 10_000.0
                vwap_slip_bps = ((realized_vwap - market_vwap) / market_vwap) * 10_000.0
            else:
                arrival_slip_bps = ((plan.arrival_price - realized_vwap) / plan.arrival_price) * 10_000.0
                vwap_slip_bps = ((market_vwap - realized_vwap) / market_vwap) * 10_000.0
        else:
            arrival_slip_bps = 0.0
            vwap_slip_bps = 0.0

        if unreconciled_slices > 0:
            report_status = "UNKNOWN_REQUIRES_RECONCILIATION"
        elif filled_qty <= 0.0:
            report_status = "REJECTED" if (rejected_slices > 0 and failed_slices == 0) else "FAILED"
        elif filled_qty < plan.parent_quantity * 0.999 or rejected_slices > 0 or failed_slices > 0:
            report_status = "PARTIALLY_COMPLETED"
        else:
            report_status = "COMPLETED"

        logger.info(
            "Algorithmic execution finished",
            algo_id=plan.algo_id,
            status=report_status,
            type=plan.algo_type.value,
            filled=round(filled_qty, 6),
            parent_qty=plan.parent_quantity,
            realized_vwap=realized_vwap,
            arrival_slippage_bps=round(arrival_slip_bps, 2),
        )

        report = AlgoExecutionReport(
            algo_id=plan.algo_id,
            symbol=plan.symbol,
            side=plan.side,
            status=report_status,
            parent_quantity=plan.parent_quantity,
            filled_quantity=round(filled_qty, 6),
            arrival_price=plan.arrival_price,
            realized_vwap=realized_vwap,
            market_vwap=market_vwap,
            arrival_slippage_bps=round(arrival_slip_bps, 2),
            market_vwap_slippage_bps=round(vwap_slip_bps, 2),
            total_fees_paid=round(total_fees, 4),
            slices_executed_count=executed_slices,
            slices_total_count=len(plan.slices),
            slices_rejected_count=rejected_slices,
            slices_failed_count=failed_slices,
            slices_unreconciled_count=unreconciled_slices,
            reconciliation_required=unreconciled_slices > 0,
            errors=errors,
        )
        self._executed_reports[plan.algo_id] = report
        return report
