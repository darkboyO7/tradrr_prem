"""Trading Intelligence Platform - Paper Trading Domain Models.

Represents virtual orders, execution traces, and portfolio positions with strict MTM valuation.
Strictly isolated from real broker orders.
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Any
import uuid
from pydantic import BaseModel, Field, model_validator


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"


class OrderStatus(str, Enum):
    NEW = "NEW"
    CREATED = "CREATED"
    VALIDATING = "VALIDATING"
    ACCEPTED = "ACCEPTED"
    SUBMITTED = "SUBMITTED"
    OPEN = "OPEN"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    REPLACED = "REPLACED"


class PaperOrder(BaseModel):
    """Virtual simulated order routed to paper trading engine."""

    order_id: str = Field(default_factory=lambda: f"ord_{uuid.uuid4().hex[:8]}")
    portfolio_id: str = "paper_portfolio_default"
    symbol: str
    canonical_symbol: str = ""
    exchange: str = "NSE"
    currency: str = "INR"
    side: OrderSide
    order_type: OrderType = OrderType.MARKET
    quantity: float
    requested_price: float = 0.0
    limit_price: float | None = None
    stop_price: float | None = None
    status: OrderStatus = OrderStatus.SUBMITTED
    filled_price: float | None = None
    filled_quantity: float = 0.0
    fee: float = 0.0
    slippage: float = 0.0
    data_source: str = "UNKNOWN"
    source_timestamp: str | None = None
    user_action: str = "MANUAL_SUBMISSION"
    rejection_reason: str | None = None
    rejection_code: str | None = None
    risk_validation: dict[str, Any] = Field(default_factory=dict)
    submitted_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    filled_at: datetime | None = None
    cancelled_at: datetime | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    prediction_id: str | None = None
    model_id: str | None = None
    signal_action: str | None = None
    calibrated_confidence: float | None = None
    timeframe: str = "5m"
    forecast_return_pct: float | None = None
    replaces_order_id: str | None = None
    replaced_by_order_id: str | None = None
    risk_token_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def set_order_currency(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("currency"):
            from paper_trading.currency import resolve_instrument_currency
            data["currency"] = resolve_instrument_currency(
                data.get("canonical_symbol") or data.get("symbol", ""),
                data.get("exchange", "NSE"),
            )
        return data


class PaperPosition(BaseModel):
    """Active or closed portfolio position with mark-to-market PnL."""

    position_id: str
    portfolio_id: str = "paper_portfolio_default"
    symbol: str
    canonical_symbol: str = ""
    exchange: str = "NSE"
    currency: str = "INR"
    side: OrderSide
    quantity: float
    entry_price: float
    current_price: float
    stop_loss: float
    take_profit: float
    unrealized_pnl: float = 0.0
    realized_pnl: float = 0.0
    fees_paid: float = 0.0
    slippage_incurred: float = 0.0
    is_open: bool = True
    opened_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    closed_at: datetime | None = None
    close_reason: str | None = None
    close_price: float | None = None
    prediction_id: str | None = None
    model_id: str | None = None
    signal_action: str | None = None
    calibrated_confidence: float | None = None
    timeframe: str = "5m"
    forecast_return_pct: float | None = None
    replaces_order_id: str | None = None
    replaced_by_order_id: str | None = None
    risk_token_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def set_order_currency(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("currency"):
            from paper_trading.currency import resolve_instrument_currency
            data["currency"] = resolve_instrument_currency(
                data.get("canonical_symbol") or data.get("symbol", ""),
                data.get("exchange", "NSE"),
            )
        return data

    def update_price(self, new_price: float) -> None:
        """Mark-to-market valuation."""
        self.current_price = new_price
        self.updated_at = datetime.now(UTC)
        if self.side == OrderSide.BUY:
            self.unrealized_pnl = round((new_price - self.entry_price) * self.quantity, 2)
        else:
            self.unrealized_pnl = round((self.entry_price - new_price) * self.quantity, 2)

    @property
    def risk_amount(self) -> float:
        """Nominal capital at risk in the position's native currency."""
        risk_per_unit = abs(self.entry_price - self.stop_loss)
        return round(risk_per_unit * self.quantity, 2)

    @property
    def estimated_exit_fee(self) -> float:
        """Estimated taker fee incurred upon market liquidation (6 bps)."""
        return round(self.current_price * self.quantity * 0.0006, 4)

    @property
    def estimated_exit_slippage(self) -> float:
        """Estimated adverse slippage incurred upon market liquidation (2.5 bps)."""
        return round(self.current_price * self.quantity * 0.00025, 4)

    @property
    def estimated_liquidation_pnl(self) -> float:
        """Net realizable P&L if position is liquidated at current market price."""
        return round(self.unrealized_pnl - self.estimated_exit_fee - self.estimated_exit_slippage, 2)

