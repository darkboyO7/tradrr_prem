"""Trading Intelligence Platform - Execution Simulator.

Simulates exchange matching engine behavior, bid/ask spread crossing,
taker/maker fee schedules, and market impact slippage.
"""

from dataclasses import dataclass
import math

from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder


@dataclass
class SimulatedExecutionReport:
    """Rich execution simulation telemetry."""

    status: OrderStatus
    requested_quantity: float
    filled_quantity: float
    remaining_quantity: float
    requested_price: float
    executed_price: float
    fee_paid: float
    slippage_amount: float
    market_gap_penalty: float
    latency_ms: float
    rejection_reason: str | None = None


class ExecutionSimulator:
    """Simulates realistic execution fills with spread and slippage penalties."""

    def __init__(
        self,
        half_spread_bps: float = 1.0,  # 1 basis point (0.01%) half-spread
        taker_fee_pct: float = 0.0006,  # 6 bps taker fee
        maker_fee_pct: float = 0.0002,  # 2 bps maker fee
        slippage_base_bps: float = 1.5,  # 1.5 bps baseline slippage
    ) -> None:
        cost_inputs = {
            "half_spread_bps": half_spread_bps,
            "taker_fee_pct": taker_fee_pct,
            "maker_fee_pct": maker_fee_pct,
            "slippage_base_bps": slippage_base_bps,
        }
        for name, value in cost_inputs.items():
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a finite, non-negative number.")
        if half_spread_bps > 10_000 or slippage_base_bps > 10_000:
            raise ValueError("Spread and slippage must not exceed 10,000 basis points per order.")
        if half_spread_bps + slippage_base_bps >= 10_000:
            raise ValueError("Combined spread and slippage must remain below 100% of the reference price.")
        if taker_fee_pct > 1 or maker_fee_pct > 1:
            raise ValueError("Fee rates must not exceed 100% per order.")
        self.half_spread_bps = half_spread_bps
        self.taker_fee_pct = taker_fee_pct
        self.maker_fee_pct = maker_fee_pct
        self.slippage_base_bps = slippage_base_bps

    def simulate_fill(
        self,
        order: PaperOrder,
        market_price: float,
    ) -> tuple[float, float, float]:
        """Calculate realistic fill price, fee amount, and total slippage in price units.

        Returns:
            Tuple of (fill_price, fee_paid, slippage_amount)
        """
        if not isinstance(market_price, (int, float)) or not math.isfinite(market_price) or market_price <= 0:
            raise ValueError("Market price must be a finite, positive number.")
        if not math.isfinite(order.quantity) or order.quantity <= 0:
            raise ValueError("Order quantity must be finite and positive.")
        if order.order_type != OrderType.MARKET:
            if order.limit_price is None or not math.isfinite(order.limit_price) or order.limit_price <= 0:
                raise ValueError("Limit orders require a finite, positive limit price.")
        half_spread = (self.half_spread_bps / 10000.0) * market_price
        base_slippage = (self.slippage_base_bps / 10000.0) * market_price

        if order.order_type == OrderType.MARKET:
            fee_rate = self.taker_fee_pct
            if order.side == OrderSide.BUY:
                fill_price = market_price + half_spread + base_slippage
                slippage = half_spread + base_slippage
            else:
                fill_price = market_price - half_spread - base_slippage
                slippage = half_spread + base_slippage
        else:
            # Passive limit order - executes at limit price without adverse slippage
            fee_rate = self.maker_fee_pct
            fill_price = order.limit_price if order.limit_price is not None else market_price
            slippage = 0.0

        if not math.isfinite(fill_price) or fill_price <= 0:
            raise ValueError("Execution assumptions produced a non-positive or non-finite fill price.")

        notional = fill_price * order.quantity
        fee = notional * fee_rate

        return round(fill_price, 4), round(fee, 4), round(slippage, 4)

    def simulate_execution(
        self,
        order: PaperOrder,
        market_price: float,
        available_liquidity_qty: float | None = None,
        gap_opening_price: float | None = None,
        circuit_band_pct: float = 0.10,
        simulated_latency_ms: float = 25.0,
    ) -> SimulatedExecutionReport:
        """Comprehensive execution simulator supporting gaps, partial fills, latency, and circuit bands.

        Never assumes orders fill at the requested price.
        """
        req_price = order.requested_price if order.requested_price > 0 else market_price

        # 1. Circuit Limit Band Rejection Check
        if order.order_type == OrderType.LIMIT and order.limit_price is not None:
            collar_upper = market_price * (1.0 + circuit_band_pct)
            collar_lower = market_price * (1.0 - circuit_band_pct)
            if order.limit_price > collar_upper or order.limit_price < collar_lower:
                return SimulatedExecutionReport(
                    status=OrderStatus.REJECTED,
                    requested_quantity=order.quantity,
                    filled_quantity=0.0,
                    remaining_quantity=order.quantity,
                    requested_price=order.limit_price,
                    executed_price=0.0,
                    fee_paid=0.0,
                    slippage_amount=0.0,
                    market_gap_penalty=0.0,
                    latency_ms=simulated_latency_ms,
                    rejection_reason=f"Limit price {order.limit_price:.2f} exceeds circuit collar [{collar_lower:.2f}, {collar_upper:.2f}].",
                )

        # 2. Market Gap Simulation
        effective_market_price = market_price
        gap_penalty = 0.0
        if gap_opening_price is not None and gap_opening_price > 0:
            if order.side == OrderSide.BUY and gap_opening_price > market_price:
                gap_penalty = gap_opening_price - market_price
                effective_market_price = gap_opening_price
            elif order.side == OrderSide.SELL and gap_opening_price < market_price:
                gap_penalty = market_price - gap_opening_price
                effective_market_price = gap_opening_price

        # 3. Partial Fill Liquidity Determination
        if available_liquidity_qty is not None and available_liquidity_qty < order.quantity:
            filled_qty = max(0.0, available_liquidity_qty)
            rem_qty = round(order.quantity - filled_qty, 8)
            status = OrderStatus.PARTIALLY_FILLED if filled_qty > 0 else OrderStatus.REJECTED
            rejection_reason = "Insufficient market depth; partial fill executed." if filled_qty > 0 else "Zero book liquidity available."
        else:
            filled_qty = order.quantity
            rem_qty = 0.0
            status = OrderStatus.FILLED
            rejection_reason = None

        if filled_qty <= 0.0:
            return SimulatedExecutionReport(
                status=OrderStatus.REJECTED,
                requested_quantity=order.quantity,
                filled_quantity=0.0,
                remaining_quantity=order.quantity,
                requested_price=req_price,
                executed_price=0.0,
                fee_paid=0.0,
                slippage_amount=0.0,
                market_gap_penalty=round(gap_penalty, 4),
                latency_ms=simulated_latency_ms,
                rejection_reason=rejection_reason,
            )

        # 4. Spread, Slippage, and Fill Price
        half_spread = (self.half_spread_bps / 10000.0) * effective_market_price
        # Market impact scales with size relative to normal lot
        impact_factor = 1.0 + max(0.0, math.log10(max(1.0, order.quantity / 50.0)))
        base_slippage = (self.slippage_base_bps / 10000.0) * effective_market_price * impact_factor

        if order.order_type == OrderType.MARKET:
            fee_rate = self.taker_fee_pct
            if order.side == OrderSide.BUY:
                exec_price = effective_market_price + half_spread + base_slippage
                slippage = half_spread + base_slippage
            else:
                exec_price = effective_market_price - half_spread - base_slippage
                slippage = half_spread + base_slippage
        else:
            fee_rate = self.maker_fee_pct
            exec_price = order.limit_price if order.limit_price is not None else effective_market_price
            slippage = 0.0

        notional = exec_price * filled_qty
        fee = notional * fee_rate

        return SimulatedExecutionReport(
            status=status,
            requested_quantity=order.quantity,
            filled_quantity=round(filled_qty, 8),
            remaining_quantity=round(rem_qty, 8),
            requested_price=round(req_price, 4),
            executed_price=round(exec_price, 4),
            fee_paid=round(fee, 4),
            slippage_amount=round(slippage, 4),
            market_gap_penalty=round(gap_penalty, 4),
            latency_ms=simulated_latency_ms,
            rejection_reason=rejection_reason,
        )
