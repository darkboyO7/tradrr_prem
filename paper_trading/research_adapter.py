"""Isolated Paper Research Simulator (Phase 14.3 Task C).

Provides token-free accounting and stress-simulation workflows strictly for offline
research/unit mathematics tests. Hard-blocked from reading or modifying any path
under production `data/` and separate from all production PaperTradingEngine entry points.
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.config import settings
from core.symbol_resolver import SymbolResolver
from data.market_state import MarketStateService
from paper_trading.currency import resolve_instrument_currency
from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder


_FORBIDDEN_PROD_ROOT = Path("data").resolve()


def assert_non_production_path(path: Path | str, label: str) -> Path:
    """Raise PermissionError if `path` resides inside production `data/` directory."""
    resolved = Path(path).resolve()
    try:
        resolved.relative_to(_FORBIDDEN_PROD_ROOT)
    except ValueError:
        return resolved
    raise PermissionError(
        f"IsolatedPaperResearchSimulator blocked from accessing production path for "
        f"{label}: {resolved} (inside {_FORBIDDEN_PROD_ROOT})."
    )


class IsolatedPaperResearchSimulator(PaperTradingEngine):
    """Explicit research-only simulator bound to isolated temporary storage."""

    def __init__(
        self,
        research_dir: Path | str | None = None,
        initial_cash: float = 100000.0,
        initial_cash_usd: float | None = None,
        ledger: PaperOrderLedger | None = None,
        **kwargs: Any,
    ) -> None:
        if ledger is None:
            if research_dir is None:
                raise ValueError(
                    "IsolatedPaperResearchSimulator requires explicit non-production "
                    "`research_dir` or an isolated `PaperOrderLedger`."
                )
            base = assert_non_production_path(research_dir, "research_dir")
            base.mkdir(parents=True, exist_ok=True)
            ledger = PaperOrderLedger(
                ledger_path=base / "research_orders.jsonl",
                positions_path=base / "research_positions.jsonl",
                outcomes_path=base / "research_outcomes.jsonl",
                risk_state_path=base / "research_risk_state.json",
                session_state_path=base / "research_session_state.json",
            )
        else:
            for attr in (
                "ledger_path",
                "positions_path",
                "outcomes_path",
                "risk_state_path",
                "session_state_path",
            ):
                val = getattr(ledger, attr, None)
                if val is None:
                    raise PermissionError(
                        f"IsolatedPaperResearchSimulator requires explicit `{attr}` on ledger."
                    )
                assert_non_production_path(val, attr)

        super().__init__(
            initial_cash=initial_cash,
            initial_cash_usd=initial_cash_usd,
            ledger=ledger,
            **kwargs,
        )
        self._assert_isolated_paths()

    def _assert_isolated_paths(self) -> None:
        """Fail closed if any ledger path points into production `data/`."""
        if self._ledger is None:
            raise PermissionError("IsolatedPaperResearchSimulator has no bound ledger.")
        for attr in (
            "ledger_path",
            "positions_path",
            "outcomes_path",
            "risk_state_path",
            "session_state_path",
        ):
            assert_non_production_path(getattr(self._ledger, attr), attr)

    def simulate_order_object(
        self,
        order: PaperOrder,
        current_market_price: float,
    ) -> PaperOrder:
        """Simulate direct PaperOrder accounting in isolated storage without risk tokens."""
        with self._lock:
            self._assert_isolated_paths()
            target_sym = order.canonical_symbol or order.symbol
            if self._is_quarantined_symbol(target_sym):
                order.status = OrderStatus.REJECTED
                order.rejection_code = "QUOTEX_EXECUTION_QUARANTINED"
                order.rejection_reason = (
                    f"Order rejected: Instrument '{target_sym}' is permanently quarantined."
                )
                self.orders.append(order)
                self._ledger.record_order(order)
                return order

            if (
                current_market_price is None
                or not math.isfinite(current_market_price)
                or current_market_price <= 0
            ):
                order.status = OrderStatus.REJECTED
                order.rejection_reason = "Invalid market price"
                self.orders.append(order)
                self._ledger.record_order(order)
                return order

            if order.quantity is None or not math.isfinite(order.quantity) or order.quantity <= 0:
                order.status = OrderStatus.REJECTED
                order.rejection_reason = "Invalid quantity"
                self.orders.append(order)
                self._ledger.record_order(order)
                return order

            order.user_action = order.user_action or "RESEARCH_MATH_SIMULATION"
            self.orders.append(order)
            self._fill_market_order(order, current_market_price)
            self._ledger.record_order(order)
            return order

    def simulate_research_order(
        self,
        symbol: str,
        side: OrderSide | str,
        order_type: OrderType | str = OrderType.MARKET,
        quantity: float = 1.0,
        limit_price: float | None = None,
        stop_price: float | None = None,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        current_market_price: float | None = None,
        available_liquidity_qty: float | None = None,
        client_order_id: str | None = None,
        prediction_id: str | None = None,
        model_id: str | None = None,
    ) -> tuple[bool, PaperOrder | None, str]:
        """Run isolated paper portfolio accounting & risk-gate math without production tokens."""
        with self._lock:
            self._assert_isolated_paths()
            side_enum = side if isinstance(side, OrderSide) else OrderSide(str(side).upper())
            type_enum = (
                order_type
                if isinstance(order_type, OrderType)
                else OrderType(str(order_type).upper())
            )
            order_id = client_order_id or f"res_{uuid.uuid4().hex[:12]}"

            if self._is_quarantined_symbol(symbol):
                rej_msg = f"Instrument '{symbol}' is permanently quarantined (Quotex / OTC / binary option)."
                return (
                    False,
                    self._make_rejected_order(
                        order_id,
                        symbol,
                        side_enum,
                        type_enum,
                        quantity,
                        "QUOTEX_EXECUTION_QUARANTINED",
                        rej_msg,
                    ),
                    rej_msg,
                )

            inst = SymbolResolver.resolve(symbol)
            canon_sym = inst.canonical_symbol if inst is not None else str(symbol).strip().upper()
            exchange = inst.exchange if inst is not None else "NSE"

            if quantity is None or not math.isfinite(quantity) or quantity <= 0:
                rej_msg = f"Invalid quantity ({quantity})."
                return (
                    False,
                    self._make_rejected_order(
                        order_id,
                        canon_sym,
                        side_enum,
                        type_enum,
                        float(quantity or 0.0),
                        "INVALID_QUANTITY",
                        rej_msg,
                        canon=canon_sym,
                        exch=exchange,
                    ),
                    rej_msg,
                )

            market_state = MarketStateService.get_instance().get_state(canon_sym)
            market_price = (
                float(current_market_price)
                if current_market_price is not None and current_market_price > 0
                else (float(market_state.last_price) if market_state and market_state.last_price > 0 else 0.0)
            )
            ref_price = float(limit_price or stop_price or market_price or 0.0)
            if ref_price <= 0:
                rej_msg = f"Unavailable or invalid reference price ({ref_price}) for {canon_sym}."
                return (
                    False,
                    self._make_rejected_order(
                        order_id,
                        canon_sym,
                        side_enum,
                        type_enum,
                        quantity,
                        "UNAVAILABLE_PRICE",
                        rej_msg,
                        canon=canon_sym,
                        exch=exchange,
                    ),
                    rej_msg,
                )

            sl = float(stop_loss) if stop_loss is not None else round(
                ref_price * (0.99 if side_enum == OrderSide.BUY else 1.01), 4
            )
            tp = float(take_profit) if take_profit is not None else round(
                ref_price * (1.02 if side_enum == OrderSide.BUY else 0.98), 4
            )

            if side_enum == OrderSide.BUY and (sl >= ref_price or tp <= ref_price):
                rej_code = "INVALID_STOP_LOSS" if sl >= ref_price else "INVALID_TAKE_PROFIT"
                rej_msg = f"Invalid BUY SL ({sl}) / TP ({tp}) relative to {ref_price}."
                return (
                    False,
                    self._make_rejected_order(
                        order_id, canon_sym, side_enum, type_enum, quantity, rej_code, rej_msg, canon=canon_sym, exch=exchange
                    ),
                    rej_msg,
                )
            if side_enum == OrderSide.SELL and (sl <= ref_price or tp >= ref_price):
                rej_code = "INVALID_STOP_LOSS" if sl <= ref_price else "INVALID_TAKE_PROFIT"
                rej_msg = f"Invalid SELL SL ({sl}) / TP ({tp}) relative to {ref_price}."
                return (
                    False,
                    self._make_rejected_order(
                        order_id, canon_sym, side_enum, type_enum, quantity, rej_code, rej_msg, canon=canon_sym, exch=exchange
                    ),
                    rej_msg,
                )

            risk_unit = abs(ref_price - sl)
            reward_unit = abs(tp - ref_price)
            rr_ratio = reward_unit / risk_unit if risk_unit > 0 else 0.0
            min_rr = float(getattr(settings, "PAPER_MIN_RISK_REWARD_RATIO", 1.2))
            if rr_ratio < min_rr:
                rej_msg = f"Risk/Reward ({rr_ratio:.2f}) < minimum ({min_rr:.2f})."
                return (
                    False,
                    self._make_rejected_order(
                        order_id, canon_sym, side_enum, type_enum, quantity, "UNFAVORABLE_RISK_REWARD", rej_msg, canon=canon_sym, exch=exchange
                    ),
                    rej_msg,
                )

            current_eq = self.equity
            order_curr = resolve_instrument_currency(canon_sym, exchange)
            curr_cash = min(self.cash, self.cash_by_currency.get(order_curr, self.cash))
            curr_buying_power = min(self.buying_power, curr_cash)
            curr_sym = "₹" if order_curr == "INR" else "$"
            if side_enum == OrderSide.BUY and (quantity * ref_price) > curr_buying_power:
                return (
                    False,
                    self._make_rejected_order(
                        order_id, canon_sym, side_enum, type_enum, quantity, "INSUFFICIENT_FUNDS", "Insufficient virtual funds.", canon=canon_sym, exch=exchange
                    ),
                    "Insufficient virtual funds.",
                )

            if self.session_start_equity > 0:
                daily_loss = (self.session_start_equity - current_eq) / self.session_start_equity
                if daily_loss >= self.max_daily_loss_pct:
                    return (
                        False,
                        self._make_rejected_order(
                            order_id, canon_sym, side_enum, type_enum, quantity, "DAILY_LOSS_LIMIT_REACHED", "Daily simulated loss limit exceeded.", canon=canon_sym, exch=exchange
                        ),
                        "Daily simulated loss limit exceeded.",
                    )

            trade_risk = quantity * risk_unit
            curr_eq = self.get_equity_by_currency().get(order_curr, current_eq)
            curr_risk_cap = self.max_risk_per_trade_by_currency.get(
                order_curr, self.max_risk_per_trade_inr if order_curr == "INR" else 50.0
            )
            max_allowed_risk = min(curr_eq * self.risk_per_trade_pct, curr_risk_cap)
            if trade_risk > (max_allowed_risk + 1e-4):
                msg = f"Risk {curr_sym}{trade_risk:.2f} > max {curr_sym}{max_allowed_risk:.2f}."
                return (
                    False,
                    self._make_rejected_order(
                        order_id, canon_sym, side_enum, type_enum, quantity, "TRADE_RISK_EXCEEDED", msg, canon=canon_sym, exch=exchange
                    ),
                    msg,
                )

            paper_order = PaperOrder(
                order_id=order_id,
                portfolio_id="research_isolated_portfolio",
                symbol=symbol,
                canonical_symbol=canon_sym,
                exchange=exchange,
                currency=order_curr,
                side=side_enum,
                order_type=type_enum,
                quantity=quantity,
                requested_price=ref_price,
                limit_price=limit_price,
                stop_price=stop_price,
                stop_loss=sl,
                take_profit=tp,
                status=OrderStatus.ACCEPTED,
                user_action="RESEARCH_MATH_SIMULATION",
                prediction_id=prediction_id,
                model_id=model_id,
                submitted_at=datetime.now(UTC),
            )

            self._fill_market_order(paper_order, market_price or ref_price, partial_qty=available_liquidity_qty)
            self.orders.append(paper_order)
            self._ledger.record_order(paper_order)
            return True, paper_order, f"Research simulation filled @ {paper_order.filled_price:.4f}"
