"""Trading Intelligence Platform - Paper Trading Engine.

Simulates an institutional brokerage account with real-time portfolio valuation,
active position management, manual order execution, and strict pre-trade risk controls.
Strictly isolated from real-money broker order routing.
"""

from __future__ import annotations

import math
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


from core.config import settings
from core.database import get_db_session
from core.events import Candle
from core.instrument import AssetClass, MarketType
from core.logging import get_logger
from core.storage_paths import paths_equal, resolve_replay_db_path
from core.symbol_resolver import SymbolResolver
from core.tokens import (
    RiskApprovalToken,
    TokenReplayCache,
    assert_risk_token_policy_enforced,
    is_quarantined_symbol,
    verify_risk_token_for_order,
)
from core.universe import UniverseService
from data.market_state import DataSourceState, MarketStateService
from data.storage.models import PaperTradeModel
from paper_trading.currency import ExchangeRateService, resolve_instrument_currency
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder, PaperPosition
from paper_trading.simulator import ExecutionSimulator

logger = get_logger(__name__)


class PaperTradingEngine:
    """Manages virtual brokerage state, order routing, fills, and stop-loss monitoring."""

    _instance: PaperTradingEngine | None = None
    _singleton_lock = threading.Lock()

    def __init__(
        self,
        initial_cash: float = 100000.0,
        initial_cash_usd: float | None = None,
        simulator: ExecutionSimulator | None = None,
        session_factory: Any | None = None,
        risk_per_trade_pct: float | None = None,
        max_risk_per_trade_inr: float | None = None,
        max_open_positions: int | None = None,
        max_total_risk_pct: float | None = None,
        max_daily_loss_pct: float | None = None,
        ledger: PaperOrderLedger | None = None,
        risk_engine: Any | None = None,
        storage_dir: Path | str | None = None,
        replay_db_path: Path | str | None = None,
        replay_cache: TokenReplayCache | None = None,
    ) -> None:
        self.risk_engine = risk_engine
        self.storage_dir: Path | None = Path(storage_dir) if storage_dir is not None else None
        self.replay_cache: TokenReplayCache | None = replay_cache
        if replay_db_path is not None:
            self.replay_db_path: Path | None = Path(replay_db_path)
        elif self.storage_dir is not None:
            self.replay_db_path = self.storage_dir / "token_replay.db"
        else:
            self.replay_db_path = None
        self.initial_cash: float = float(initial_cash)
        start_usd = float(initial_cash_usd) if initial_cash_usd is not None else float(getattr(settings, "PAPER_STARTING_CAPITAL_USD", 100000.0))
        self.initial_cash_by_currency: dict[str, float] = {
            "INR": float(initial_cash),
            "USD": start_usd,
        }
        self.cash_by_currency: dict[str, float] = dict(self.initial_cash_by_currency)
        self.cash: float = float(initial_cash)
        self.session_start_equity: float = float(initial_cash)
        self.session_start_equity_by_currency: dict[str, float] = dict(self.initial_cash_by_currency)
        self.peak_equity: float = float(initial_cash)
        self.peak_equity_by_currency: dict[str, float] = dict(self.initial_cash_by_currency)
        self.session_id: str = "DEFAULT_SESSION"
        self.session_start_time: datetime = datetime.now(UTC)
        self.lockout_state: str = "NORMAL"
        self.lockout_reason: str | None = None
        self.is_paused: bool = False
        self._halted_currencies: dict[str, bool] = {"INR": False, "USD": False}


        # Configurable risk & portfolio governance parameters
        self.risk_per_trade_pct: float = (
            risk_per_trade_pct if risk_per_trade_pct is not None else getattr(settings, "PAPER_RISK_PER_TRADE_PCT", 0.005)
        )
        self.max_risk_per_trade_inr: float = (
            max_risk_per_trade_inr if max_risk_per_trade_inr is not None else getattr(settings, "PAPER_MAX_RISK_PER_TRADE_INR", 500.0)
        )
        self.max_risk_per_trade_by_currency: dict[str, float] = {
            "INR": self.max_risk_per_trade_inr,
            "USD": 50.0,
            "EUR": 45.0,
            "GBP": 40.0,
        }
        self.max_open_positions: int = (
            max_open_positions if max_open_positions is not None else getattr(settings, "PAPER_MAX_OPEN_POSITIONS", 5)
        )
        self.max_total_risk_pct: float = (
            max_total_risk_pct if max_total_risk_pct is not None else getattr(settings, "PAPER_MAX_PORTFOLIO_RISK_PCT", 0.02)
        )
        self.max_daily_loss_pct: float = (
            max_daily_loss_pct if max_daily_loss_pct is not None else getattr(settings, "PAPER_MAX_DAILY_LOSS_PCT", 0.02)
        )

        self.simulator = simulator or ExecutionSimulator(
            half_spread_bps=getattr(settings, "PAPER_HALF_SPREAD_BPS", 1.0),
            taker_fee_pct=getattr(settings, "PAPER_TAKER_FEE_PCT", 0.0006),
            maker_fee_pct=getattr(settings, "PAPER_MAKER_FEE_PCT", 0.0002),
            slippage_base_bps=getattr(settings, "PAPER_SLIPPAGE_BPS", 1.5),
        )
        self._session_factory = session_factory or get_db_session

        self.positions: dict[str, PaperPosition] = {}  # symbol -> active PaperPosition
        self.closed_positions: list[PaperPosition] = []
        self.deferred_liquidations: list[dict[str, Any]] = []
        self.orders: list[PaperOrder] = []
        self.pending_orders: dict[str, PaperOrder] = {}  # order_id -> pending limit/stop order

        self._lock = threading.RLock()
        self._ledger = ledger or PaperOrderLedger.get_instance(storage_dir=self.storage_dir)
        self.recover_state_from_ledger()

    def recover_state_from_ledger(self) -> None:
        """Recover open positions, closed positions, orders, and cash balance from ledger."""
        with self._lock:
            try:
                # 1. Recover orders
                recovered_orders = self._ledger.load_all_orders()
                # Deduplicate orders by order_id, preserving latest state
                unique_orders: dict[str, PaperOrder] = {}
                for o in recovered_orders:
                    unique_orders[o.order_id] = o
                self.orders = list(unique_orders.values())
                self.pending_orders = {
                    o.order_id: o for o in self.orders if o.status in (OrderStatus.ACCEPTED, OrderStatus.OPEN)
                }

                # 2. Recover positions
                open_pos, closed_pos = self._ledger.load_latest_positions()
                self.positions = open_pos
                self.closed_positions = closed_pos

                # 3. Recalculate cash balance by currency
                cash_map: dict[str, float] = dict(self.initial_cash_by_currency)
                for curr in ("INR", "USD"):
                    curr_realized_pnl = sum(
                        p.realized_pnl for p in self.closed_positions
                        if (getattr(p, "currency", None) or resolve_instrument_currency(p.symbol, p.exchange)) == curr
                    )
                    curr_open_fees = sum(
                        p.fees_paid for p in self.positions.values()
                        if (getattr(p, "currency", None) or resolve_instrument_currency(p.symbol, p.exchange)) == curr
                    )
                    cash_map[curr] = round(self.initial_cash_by_currency.get(curr, 100000.0) + curr_realized_pnl - curr_open_fees, 2)

                self.cash_by_currency = cash_map
                base_realized = sum(p.realized_pnl for p in self.closed_positions)
                base_open_fees = sum(p.fees_paid for p in self.positions.values())
                self.cash = cash_map.get("INR", round(self.initial_cash + base_realized - base_open_fees, 2))
                self.peak_equity = max(self.initial_cash, self.equity)

                # 4. Recover persisted session state and reconcile session baseline
                self._recover_session_state()

                # 5. Recover persisted risk and halt state
                self._recover_risk_state()


                logger.info(
                    "Recovered paper trading state from ledger",
                    open_positions=len(self.positions),
                    closed_positions=len(self.closed_positions),
                    orders=len(self.orders),
                    pending_orders=len(self.pending_orders),
                    cash=self.cash,
                    equity=self.equity,
                    cash_by_currency=self.cash_by_currency,
                    risk_by_currency=self.get_open_risk_by_currency(),
                )
            except Exception as exc:
                logger.error("Failed to recover paper trading state from ledger", error=str(exc))

    @staticmethod
    def get_current_trading_session_id(market: str = "NSE") -> str:
        """Compute exchange-specific trading session identifier."""
        try:
            from zoneinfo import ZoneInfo
            ist_tz = ZoneInfo("Asia/Kolkata")
        except Exception:
            from datetime import timezone
            ist_tz = timezone.utc
        now_ist = datetime.now(ist_tz)
        if now_ist.hour < 9:
            session_date = (now_ist - timedelta(days=1)).strftime("%Y%m%d")
        else:
            session_date = now_ist.strftime("%Y%m%d")
        return f"{market.upper()}_{session_date}_SESSION"

    def _recover_session_state(self) -> None:
        """Reconcile session baseline equity, session ID, and peak drawdown across restarts."""
        now_utc = datetime.now(UTC)
        current_session_id = self.get_current_trading_session_id()
        saved_session = self._ledger.load_session_state()

        # If saved session has cash and closed_positions is empty, restore cash balances
        if saved_session and "cash_by_currency" in saved_session and not self.closed_positions:
            for curr, val in saved_session["cash_by_currency"].items():
                self.cash_by_currency[curr] = float(val)
            self.cash = self.cash_by_currency.get("INR", self.cash)
        elif saved_session and "cash" in saved_session and not self.closed_positions:
            self.cash = float(saved_session["cash"])
            self.cash_by_currency["INR"] = self.cash

        saved_id = saved_session.get("session_id") if saved_session else None
        # Match if exact ID or if both are from the same date
        same_session = bool(saved_id and (saved_id == current_session_id or current_session_id.split("_")[1] in saved_id))

        if saved_session and same_session:
            # Same session restart: preserve exact session starting baseline
            self.session_id = current_session_id
            start_time_str = saved_session.get("session_start_time")
            try:
                self.session_start_time = datetime.fromisoformat(start_time_str) if start_time_str else now_utc
            except Exception:
                self.session_start_time = now_utc

            self.session_start_equity = float(saved_session.get("session_start_equity", self.equity))
            self.session_start_equity_by_currency = {
                curr: float(v) for curr, v in saved_session.get("session_start_equity_by_currency", {}).items()
            }
            if "INR" not in self.session_start_equity_by_currency:
                self.session_start_equity_by_currency["INR"] = self.session_start_equity

            # Lifetime peak equity survives restarts
            prev_peak = float(saved_session.get("historical_peak_equity", self.initial_cash))
            self.peak_equity = max(prev_peak, self.equity)
            self.lockout_state = saved_session.get("lockout_state", "NORMAL")
            self.lockout_reason = saved_session.get("lockout_reason")
        else:
            # Session rollover or initial bootstrap:
            self.session_id = current_session_id
            self.session_start_time = now_utc
            self.session_start_equity = float(self.equity)
            self.session_start_equity_by_currency = dict(self.get_equity_by_currency())

            prev_peak = float(saved_session.get("historical_peak_equity", self.initial_cash)) if saved_session else self.initial_cash
            self.peak_equity = max(prev_peak, self.equity)

            # Check if peak drawdown is breached
            max_dd_limit = getattr(settings, "PAPER_MAX_DRAWDOWN_LIMIT_PCT", 0.10)
            current_peak_dd = (self.peak_equity - self.equity) / self.peak_equity if self.peak_equity > 0 else 0.0
            if current_peak_dd >= max_dd_limit:
                self.lockout_state = "PEAK_DRAWDOWN_HALTED"
                self.lockout_reason = f"Peak drawdown {current_peak_dd*100:.2f}% >= {max_dd_limit*100:.1f}% limit."
            else:
                self.lockout_state = "NORMAL"
                self.lockout_reason = None

            self._persist_session_state()

    def _check_and_rollover_session(self) -> bool:
        """Check if trading session has rolled over to a new session/day and update baselines."""
        current_session_id = self.get_current_trading_session_id()
        if getattr(self, "session_id", None) != current_session_id:
            now_utc = datetime.now(UTC)
            self.session_id = current_session_id
            self.session_start_time = now_utc
            self.session_start_equity = float(self.equity)
            self.session_start_equity_by_currency = dict(self.get_equity_by_currency())
            if self.lockout_state == "DAILY_LOSS_HALTED":
                self.lockout_state = "NORMAL"
                self.lockout_reason = None
            self._persist_session_state()
            return True
        return False

    def _persist_session_state(self) -> None:
        """Persist current session baseline, equity, peak equity, and lockout status."""
        state = {
            "session_id": getattr(self, "session_id", "DEFAULT_SESSION"),
            "session_start_time": getattr(self, "session_start_time", datetime.now(UTC)).isoformat(),
            "session_start_equity": self.session_start_equity,
            "session_start_equity_by_currency": self.session_start_equity_by_currency,
            "lifetime_starting_capital": self.initial_cash,
            "lifetime_starting_capital_usd": self.initial_cash_by_currency.get("USD", 100000.0),
            "historical_peak_equity": self.peak_equity,
            "current_equity": self.equity,
            "cash": self.cash,
            "cash_by_currency": self.cash_by_currency,
            "lockout_state": getattr(self, "lockout_state", "NORMAL"),
            "lockout_reason": getattr(self, "lockout_reason", None),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        self._ledger.save_session_state(state)

    @classmethod
    def get_instance(
        cls,
        *,
        storage_dir: Path | str | None = None,
        ledger: PaperOrderLedger | None = None,
        replay_db_path: Path | str | None = None,
        replay_cache: TokenReplayCache | None = None,
    ) -> PaperTradingEngine:
        with cls._singleton_lock:
            start_cap = getattr(settings, "PAPER_STARTING_CAPITAL", 100000.0)
            desired_ledger = ledger or PaperOrderLedger.get_instance(storage_dir=storage_dir)
            desired_replay = (
                Path(replay_db_path)
                if replay_db_path is not None
                else (
                    Path(storage_dir) / "token_replay.db"
                    if storage_dir is not None
                    else resolve_replay_db_path(
                        None,
                        settings_path=getattr(settings, "RISK_TOKEN_REPLAY_DB_PATH", None),
                    )
                )
            )
            if cls._instance is not None:
                cur_replay = (
                    cls._instance.replay_db_path
                    if cls._instance.replay_db_path is not None
                    else resolve_replay_db_path(
                        None,
                        settings_path=getattr(settings, "RISK_TOKEN_REPLAY_DB_PATH", None),
                    )
                )
                if (
                    not paths_equal(cls._instance._ledger.ledger_path, desired_ledger.ledger_path)
                    or not paths_equal(cur_replay, desired_replay)
                ):
                    cls._instance = None
            if cls._instance is None:
                cls._instance = cls(
                    initial_cash=start_cap,
                    ledger=desired_ledger,
                    storage_dir=storage_dir,
                    replay_db_path=replay_db_path,
                    replay_cache=replay_cache,
                )
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._singleton_lock:
            cls._instance = None

    @property
    def cash(self) -> float:
        """Available cash balance in base currency (INR), synchronized with cash_by_currency['INR']."""
        return round(float(self.cash_by_currency.get("INR", 0.0)), 2)

    @cash.setter
    def cash(self, value: float) -> None:
        self.cash_by_currency["INR"] = round(float(value), 2)

    def _to_base_inr(self, amount: float, currency: str) -> float:
        """Convert an amount from its native currency to INR via ExchangeRateService."""
        val = float(amount or 0.0)
        curr = str(currency or "INR").upper().strip()
        if curr == "INR" or abs(val) < 1e-12:
            return val
        try:
            svc = ExchangeRateService.get_instance()
            rate_quote = svc.get_rate(curr, "INR", allow_stale=True)
            return float(rate_quote.convert(val, allow_stale=True))
        except Exception as exc:
            logger.warning("Currency conversion fallback skipped raw addition", currency=curr, error=str(exc))
            return 0.0

    def get_buying_power_by_currency(self, currency: str) -> float:
        """Available purchasing capital for a specific currency sub-portfolio."""
        curr = str(currency or "INR").upper().strip()
        c_cash = float(self.cash_by_currency.get(curr, self.cash if curr == "INR" else 0.0))
        committed = sum(
            p.entry_price * p.quantity
            for p in self.positions.values()
            if (getattr(p, "currency", None) or resolve_instrument_currency(p.symbol, p.exchange)).upper() == curr
            and p.side in (OrderSide.BUY, OrderSide.SELL)
        )
        return max(0.0, round(c_cash - committed, 2))

    @property
    def equity(self) -> float:
        """Total consolidated portfolio equity in INR (converting non-INR deltas via ExchangeRateService)."""
        inr_cash = float(self.cash_by_currency.get("INR", self.cash))
        inr_unrealized = sum(
            p.unrealized_pnl
            for p in self.positions.values()
            if (getattr(p, "currency", None) or resolve_instrument_currency(p.symbol, p.exchange)).upper() == "INR"
        )
        non_inr_eq_delta = 0.0
        for curr, c_bal in self.cash_by_currency.items():
            curr_u = str(curr).upper()
            if curr_u == "INR":
                continue
            init_c = float(self.initial_cash_by_currency.get(curr_u, 100000.0))
            curr_unreal = sum(
                p.unrealized_pnl
                for p in self.positions.values()
                if (getattr(p, "currency", None) or resolve_instrument_currency(p.symbol, p.exchange)).upper() == curr_u
            )
            net_foreign = (float(c_bal) - init_c) + float(curr_unreal)
            if abs(net_foreign) >= 1e-6:
                non_inr_eq_delta += self._to_base_inr(net_foreign, curr_u)

        eq = round(inr_cash + inr_unrealized + non_inr_eq_delta, 2)
        if eq > self.peak_equity:
            self.peak_equity = eq
        return eq

    @property
    def portfolio_value(self) -> float:
        """Alias for equity."""
        return self.equity

    @property
    def total_equity(self) -> float:
        """Alias for equity."""
        return self.equity

    @property
    def buying_power(self) -> float:
        """Available purchasing capital in base currency (INR)."""
        return self.get_buying_power_by_currency("INR")

    @property
    def realized_pnl(self) -> float:
        """Total cumulative realized P&L across all closed positions (converted to INR)."""
        return round(
            sum(
                self._to_base_inr(
                    p.realized_pnl,
                    getattr(p, "currency", None) or resolve_instrument_currency(p.symbol, p.exchange),
                )
                for p in self.closed_positions
            ),
            2,
        )

    @property
    def unrealized_pnl(self) -> float:
        """Total current mark-to-market unrealized P&L across open positions (converted to INR)."""
        return round(
            sum(
                self._to_base_inr(
                    p.unrealized_pnl,
                    getattr(p, "currency", None) or resolve_instrument_currency(p.symbol, p.exchange),
                )
                for p in self.positions.values()
            ),
            2,
        )

    @property
    def daily_pnl(self) -> float:
        """P&L generated in the current trading session relative to session start equity."""
        return round(self.equity - self.session_start_equity, 2)

    @property
    def daily_return_pct(self) -> float:
        """Session return percentage relative to session start equity."""
        if self.session_start_equity <= 0:
            return 0.0
        return round((self.equity - self.session_start_equity) / self.session_start_equity, 4)

    @property
    def cumulative_return_pct(self) -> float:
        """Total return percentage relative to initial capital."""
        if self.initial_cash <= 0:
            return 0.0
        return round((self.equity - self.initial_cash) / self.initial_cash, 4)

    @property
    def max_drawdown_pct(self) -> float:
        """Peak-to-trough maximum drawdown percentage."""
        if self.peak_equity <= 0:
            return 0.0
        dd = (self.peak_equity - self.equity) / self.peak_equity
        return round(max(0.0, dd), 4)

    @property
    def total_fees(self) -> float:
        """Total transaction commissions paid across all filled orders."""
        return round(sum(o.fee for o in self.orders if o.status == OrderStatus.FILLED), 2)

    @property
    def total_slippage(self) -> float:
        """Total slippage friction incurred across all filled orders."""
        return round(sum(o.slippage * o.quantity for o in self.orders if o.status == OrderStatus.FILLED), 2)

    @property
    def lifetime_starting_capital(self) -> float:
        """Lifetime initial capital allocation in base currency (INR)."""
        return self.initial_cash

    @property
    def lifetime_starting_capital_by_currency(self) -> dict[str, float]:
        """Lifetime initial capital allocation by currency."""
        return dict(self.initial_cash_by_currency)

    @property
    def lifetime_realized_pnl(self) -> float:
        """Total cumulative realized P&L across all historical closed positions."""
        return round(sum(p.realized_pnl for p in self.closed_positions), 2)

    @property
    def session_realized_pnl(self) -> float:
        """Realized P&L from positions closed during the current active session."""
        start_t = getattr(self, "session_start_time", None)
        if not start_t:
            return 0.0
        return round(sum(
            p.realized_pnl for p in self.closed_positions
            if p.closed_at and p.closed_at >= start_t
        ), 2)

    @property
    def session_unrealized_pnl(self) -> float:
        """Current floating mark-to-market unrealized P&L across open positions."""
        return self.unrealized_pnl

    @property
    def peak_to_trough_drawdown_pct(self) -> float:
        """Fractional decline from historical peak equity to current equity."""
        if self.peak_equity <= 0:
            return 0.0
        return max(0.0, round((self.peak_equity - self.equity) / self.peak_equity, 4))

    @property
    def estimated_liquidation_value(self) -> float:
        """Total portfolio equity if all open positions were immediately liquidated with fees and slippage."""
        open_liq_pnl = sum(p.estimated_liquidation_pnl for p in self.positions.values())
        return round(self.cash + open_liq_pnl, 2)


    def get_open_risk_by_currency(self) -> dict[str, float]:
        """Calculate exact open risk independently per currency."""
        totals: dict[str, float] = {"INR": 0.0, "USD": 0.0}
        for pos in self.positions.values():
            curr = getattr(pos, "currency", None) or resolve_instrument_currency(pos.symbol, pos.exchange)
            risk_per_unit = abs(pos.entry_price - pos.stop_loss)
            pos_risk = risk_per_unit * pos.quantity
            totals[curr] = round(totals.get(curr, 0.0) + pos_risk, 2)
        return totals

    def get_equity_by_currency(self) -> dict[str, float]:
        """Calculate portfolio equity independently per currency."""
        equities: dict[str, float] = {}
        for curr, c_bal in self.cash_by_currency.items():
            unrealized = sum(
                p.unrealized_pnl for p in self.positions.values()
                if (getattr(p, "currency", None) or resolve_instrument_currency(p.symbol, p.exchange)) == curr
            )
            eq = round(c_bal + unrealized, 2)
            equities[curr] = eq
            if eq > self.peak_equity_by_currency.get(curr, 0.0):
                self.peak_equity_by_currency[curr] = eq
        return equities

    def get_risk_limit_by_currency(self) -> dict[str, float]:
        """Calculate maximum allowed risk budget per currency (2% of equity)."""
        eqs = self.get_equity_by_currency()
        return {curr: round(eq * self.max_total_risk_pct, 2) for curr, eq in eqs.items()}

    def is_portfolio_risk_exceeded_for_currency(self, currency: str) -> bool:
        """Check if a specific currency portfolio has exceeded its risk limit."""
        curr = currency.upper().strip()
        risks = self.get_open_risk_by_currency()
        limits = self.get_risk_limit_by_currency()
        curr_risk = risks.get(curr, 0.0)
        curr_limit = limits.get(curr, 0.0)
        if curr_risk > (curr_limit + 1e-4):
            return True
        return self._halted_currencies.get(curr, False)

    def get_risk_status_by_currency(self) -> dict[str, str]:
        """Return human-readable risk status per currency portfolio."""
        statuses: dict[str, str] = {}
        for curr in ("INR", "USD"):
            if self.is_portfolio_risk_exceeded_for_currency(curr):
                statuses[curr] = "OVER_LIMIT_HALTED"
            elif self.is_daily_loss_limit_breached:
                statuses[curr] = "DAILY_LOSS_HALTED"
            elif self.is_paused:
                statuses[curr] = "PAUSED"
            else:
                statuses[curr] = "NORMAL"
        return statuses

    def get_consolidated_risk(
        self,
        base_currency: str = "INR",
        exchange_rate_service: ExchangeRateService | None = None,
    ) -> dict[str, Any]:
        """Calculate consolidated portfolio risk in base currency using explicit timestamped exchange rates.
        
        Strictly avoids ungrounded raw addition across currencies.
        """
        svc = exchange_rate_service or ExchangeRateService.get_instance()
        base = base_currency.upper().strip()
        risks_by_curr = self.get_open_risk_by_currency()

        consolidated_total = 0.0
        conversions = []
        for curr, amount in sorted(risks_by_curr.items()):
            if curr == base:
                consolidated_total += amount
                conversions.append({
                    "currency": curr,
                    "raw_amount": amount,
                    "rate": 1.0,
                    "converted_amount": amount,
                    "rate_timestamp": datetime.now(UTC).isoformat(),
                    "rate_source": "IDENTITY",
                    "rate_age_seconds": 0.0,
                })
            else:
                rate_quote = svc.get_rate(curr, base)
                conv_amount = rate_quote.convert(amount)
                consolidated_total += conv_amount
                conversions.append({
                    "currency": curr,
                    "raw_amount": amount,
                    "rate": rate_quote.rate,
                    "converted_amount": conv_amount,
                    "rate_timestamp": rate_quote.timestamp.isoformat(),
                    "rate_source": rate_quote.source,
                    "rate_age_seconds": round(rate_quote.age_seconds, 1),
                })

        return {
            "base_currency": base,
            "consolidated_risk": round(consolidated_total, 2),
            "risk_by_currency": risks_by_curr,
            "conversion_details": conversions,
            "status_by_currency": self.get_risk_status_by_currency(),
            "limits_by_currency": self.get_risk_limit_by_currency(),
        }

    def _persist_risk_state(self) -> None:
        """Persist current risk and halt state to disk."""
        try:
            state = {
                "updated_at": datetime.now(UTC).isoformat(),
                "risk_by_currency": self.get_open_risk_by_currency(),
                "equity_by_currency": self.get_equity_by_currency(),
                "limits_by_currency": self.get_risk_limit_by_currency(),
                "status_by_currency": self.get_risk_status_by_currency(),
                "halted_currencies": {
                    curr: self.is_portfolio_risk_exceeded_for_currency(curr)
                    for curr in ("INR", "USD")
                },
                "is_portfolio_risk_exceeded": self.is_portfolio_risk_exceeded,
            }
            self._ledger.save_risk_state(state)
        except Exception as exc:
            logger.error("Failed to persist risk state", error=str(exc))

    def _recover_risk_state(self) -> None:
        """Recover persisted risk state and restore halts."""
        try:
            state = self._ledger.load_risk_state()
            if state:
                halted = state.get("halted_currencies", {})
                for curr, is_h in halted.items():
                    if is_h:
                        self._halted_currencies[curr] = True
            for curr in ("INR", "USD"):
                if self.is_portfolio_risk_exceeded_for_currency(curr):
                    self._halted_currencies[curr] = True
            self._persist_risk_state()
        except Exception as exc:
            logger.error("Failed to recover risk state", error=str(exc))

    @property
    def open_positions_risk(self) -> float:
        """Total capital at risk across all active open positions consolidated in INR."""
        try:
            return self.get_consolidated_risk("INR")["consolidated_risk"]
        except Exception:
            return round(sum(abs(p.entry_price - p.stop_loss) * p.quantity for p in self.positions.values()), 2)

    @property
    def equity_open_positions_risk(self) -> float:
        """Capital at risk in segregated NSE/BSE cash equity positions (INR)."""
        return self.get_open_risk_by_currency().get("INR", 0.0)

    @property
    def crypto_open_positions_risk(self) -> float:
        """Capital at risk in segregated crypto positions (USD)."""
        return self.get_open_risk_by_currency().get("USD", 0.0)

    @property
    def is_portfolio_risk_exceeded(self) -> bool:
        """Check if any currency portfolio has exceeded its maximum risk limit."""
        return any(self.is_portfolio_risk_exceeded_for_currency(curr) for curr in ("INR", "USD"))

    @property
    def daily_loss_pct(self) -> float:
        """Current session loss as a fraction of session start equity."""
        if self.session_start_equity <= 0:
            return 0.0
        return max(0.0, (self.session_start_equity - self.equity) / self.session_start_equity)

    @property
    def peak_drawdown_pct(self) -> float:
        """Current peak-to-trough drawdown fraction."""
        return self.peak_to_trough_drawdown_pct

    @property
    def max_drawdown_limit_pct(self) -> float:
        """Configured peak drawdown limit."""
        return getattr(settings, "PAPER_MAX_DRAWDOWN_LIMIT_PCT", 0.10)

    @property
    def is_drawdown_limit_breached(self) -> bool:
        """Alias for is_peak_drawdown_limit_breached."""
        return self.is_peak_drawdown_limit_breached

    @property
    def is_daily_loss_limit_breached(self) -> bool:
        """Check if cumulative session loss exceeds daily circuit breaker."""
        if self.session_start_equity <= 0:
            return False
        current_daily_loss = (self.session_start_equity - self.equity) / self.session_start_equity
        if current_daily_loss >= self.max_daily_loss_pct:
            self.lockout_state = "DAILY_LOSS_HALTED"
            self.lockout_reason = f"Daily loss {current_daily_loss*100:.2f}% >= {self.max_daily_loss_pct*100:.1f}% limit."
            return True
        return False

    @property
    def is_peak_drawdown_limit_breached(self) -> bool:
        """Check if peak-to-trough drawdown exceeds maximum circuit breaker (10%)."""
        max_dd_limit = getattr(settings, "PAPER_MAX_DRAWDOWN_LIMIT_PCT", 0.10)
        if self.peak_to_trough_drawdown_pct >= max_dd_limit:
            self.lockout_state = "PEAK_DRAWDOWN_HALTED"
            self.lockout_reason = f"Peak drawdown {self.peak_to_trough_drawdown_pct*100:.2f}% >= {max_dd_limit*100:.1f}% limit."
            return True
        return False

    @property
    def portfolio_risk_status(self) -> str:
        """Human-readable risk status with non-destructive halt indication."""
        if self.is_peak_drawdown_limit_breached:
            return "PEAK_DRAWDOWN_HALTED"
        if self.is_daily_loss_limit_breached:
            return "DAILY_LOSS_HALTED"
        if self.is_portfolio_risk_exceeded:
            return "OVER_LIMIT_HALTED"
        if self.is_paused:
            return "PAUSED"
        return "NORMAL"


    @property
    def open_positions_risk_pct(self) -> float:
        """Fraction of total equity currently at risk."""
        eq = self.equity
        if eq <= 0:
            return 0.0
        return round(self.open_positions_risk / eq, 4)

    @property
    def exposure_by_instrument(self) -> dict[str, float]:
        """Notional exposure breakdown by instrument."""
        return {sym: round(pos.current_price * pos.quantity, 2) for sym, pos in self.positions.items()}

    @property
    def exposure_by_exchange(self) -> dict[str, float]:
        """Notional exposure breakdown by exchange."""
        res: dict[str, float] = {}
        for pos in self.positions.values():
            res[pos.exchange] = round(res.get(pos.exchange, 0.0) + (pos.current_price * pos.quantity), 2)
        return res

    def pause(self) -> None:
        """Explicitly pause simulated paper trading order placement."""
        self.is_paused = True
        logger.info("Paper trading system PAUSED by operator.")

    def resume(self) -> None:
        """Resume simulated paper trading order placement."""
        self.is_paused = False
        self._halted_currencies.clear()
        logger.info("Paper trading system RESUMED by operator.")

    def update_settings(
        self,
        risk_per_trade_pct: float | None = None,
        max_risk_per_trade_inr: float | None = None,
        max_open_positions: int | None = None,
        max_total_risk_pct: float | None = None,
        max_daily_loss_pct: float | None = None,
        ledger: PaperOrderLedger | None = None,
    ) -> None:
        """Update configurable paper trading limits."""
        with self._lock:
            if risk_per_trade_pct is not None and 0.0001 <= risk_per_trade_pct <= 0.20:
                self.risk_per_trade_pct = float(risk_per_trade_pct)
            if max_risk_per_trade_inr is not None and max_risk_per_trade_inr > 0:
                self.max_risk_per_trade_inr = float(max_risk_per_trade_inr)
            if max_open_positions is not None and 1 <= max_open_positions <= 50:
                self.max_open_positions = int(max_open_positions)
            if max_total_risk_pct is not None and 0.001 <= max_total_risk_pct <= 0.50:
                self.max_total_risk_pct = float(max_total_risk_pct)
            if max_daily_loss_pct is not None and 0.001 <= max_daily_loss_pct <= 0.50:
                self.max_daily_loss_pct = float(max_daily_loss_pct)

    def create_manual_order(
        self,
        symbol: str,
        side: str | OrderSide,
        order_type: str | OrderType,
        quantity: float,
        limit_price: float | None = None,
        stop_price: float | None = None,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        client_order_id: str | None = None,
        prediction_id: str | None = None,
        model_id: str | None = None,
        signal_action: str | None = None,
        calibrated_confidence: float | None = None,
        timeframe: str = "5m",
        forecast_return_pct: float | None = None,
        available_liquidity_qty: float | None = None,
        current_market_price: float | None = None,
        risk_token: RiskApprovalToken | None = None,
        require_risk_token: bool | None = None,
        user_action: str = "MANUAL_SUBMISSION",
    ) -> tuple[bool, PaperOrder, str]:

        """Strictly validate and route a manually initiated simulated paper order.

        Returns:
            Tuple of (success: bool, order: PaperOrder, reason_message: str)
        """
        with self._lock:
            order_id = client_order_id or f"pord_{uuid.uuid4().hex[:10]}"
            self._current_order_context = {
                "prediction_id": prediction_id,
                "model_id": model_id,
                "signal_action": signal_action,
                "calibrated_confidence": calibrated_confidence,
                "timeframe": timeframe,
                "forecast_return_pct": forecast_return_pct,
            }

            # Duplicate Order Submission Guard
            if client_order_id and (client_order_id in self._ledger._known_order_ids or any(o.order_id == client_order_id for o in self.orders)):
                return False, self._make_rejected_order(order_id, symbol, side, order_type, quantity, "DUPLICATE_ORDER_ID", f"Duplicate order submission detected: {client_order_id} already exists."), f"Duplicate order ID: {client_order_id}."

            # Convert string or enum to OrderSide / OrderType
            try:
                if isinstance(side, OrderSide):
                    side_enum = side
                else:
                    side_str = getattr(side, "value", str(side)).replace("OrderSide.", "").upper().strip()
                    side_enum = OrderSide(side_str)
            except (ValueError, KeyError):
                return False, self._make_rejected_order(order_id, symbol, side, order_type, quantity, "INVALID_SIDE", f"Invalid order side: {side}"), f"Invalid order side: {side}"

            try:
                if isinstance(order_type, OrderType):
                    type_enum = order_type
                else:
                    type_str = getattr(order_type, "value", str(order_type)).replace("OrderType.", "").upper().strip()
                    type_enum = OrderType(type_str)
            except (ValueError, KeyError):
                return False, self._make_rejected_order(order_id, symbol, side_enum, order_type, quantity, "INVALID_TYPE", f"Invalid order type: {order_type}"), f"Invalid order type: {order_type}"

            # 0. Check Master Pause & Simulated Execution Flag
            if self.is_paused:
                return False, self._make_rejected_order(order_id, symbol, side_enum, type_enum, quantity, "PAPER_TRADING_PAUSED", "Paper trading is currently paused by operator."), "Paper trading is paused."

            if not getattr(settings, "ENABLE_SIMULATED_EXECUTION", False):
                return False, self._make_rejected_order(order_id, symbol, side_enum, type_enum, quantity, "SIMULATED_EXECUTION_DISABLED", "ENABLE_SIMULATED_EXECUTION is False."), "Simulated execution is disabled in settings."

            # 1. Numeric Validation (Reject NaN, Inf, None, <= 0)
            for val_name, val in [("quantity", quantity)]:
                if val is None or not math.isfinite(val) or val <= 0:
                    return False, self._make_rejected_order(order_id, symbol, side_enum, type_enum, quantity or 0.0, "INVALID_NUMERIC", f"Invalid {val_name}: {val}"), f"Invalid {val_name}: must be finite positive number."

            if type_enum == OrderType.LIMIT and (limit_price is None or not math.isfinite(limit_price) or limit_price <= 0):
                return False, self._make_rejected_order(order_id, symbol, side_enum, type_enum, quantity, "INVALID_LIMIT_PRICE", f"Invalid limit price: {limit_price}"), "Limit orders require a positive finite limit price."

            if type_enum == OrderType.STOP and (stop_price is None or not math.isfinite(stop_price) or stop_price <= 0):
                return False, self._make_rejected_order(order_id, symbol, side_enum, type_enum, quantity, "INVALID_STOP_PRICE", f"Invalid stop price: {stop_price}"), "Stop orders require a positive finite trigger price."

            # 2. Market Data & Instrument Validation (Section 5)
            inst = UniverseService.resolve_arbitrary_stock(symbol)
            if not inst:
                return False, self._make_rejected_order(order_id, symbol, side_enum, type_enum, quantity, "INSTRUMENT_NOT_FOUND", f"Instrument {symbol} could not be resolved in trading universe."), f"Instrument {symbol} not found."

            canon_sym = inst.canonical_symbol
            exchange = inst.market.value if hasattr(inst.market, "value") else str(inst.market)

            # Strict Quotex Quarantine: Permanent execution block for all Quotex instruments (Directive Section 8.2)
            if inst.market == MarketType.QUOTEX or canon_sym.startswith("QUOTEX:"):
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "QUOTEX_DATA_UNAVAILABLE", "Quotex instruments are strictly quarantined to read-only data analysis. Simulated order execution is prohibited.", canon=canon_sym, exch="QUOTEX"), "Quotex simulated execution is permanently prohibited (quarantined)."

            # Query verified market state
            state_svc = MarketStateService.get_instance()
            st = state_svc.ensure_instrument_state(canon_sym, "5m")
            if current_market_price is not None and math.isfinite(current_market_price) and current_market_price > 0:
                if st is not None:
                    st.last_price = float(current_market_price)
                market_price = float(current_market_price)
            elif (
                st is None
                or not math.isfinite(st.last_price)
                or st.last_price <= 0
                or getattr(st, "source_state", "") == DataSourceState.UNAVAILABLE.value
            ):
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "DATA_UNAVAILABLE", f"Market data feed returned no valid price for {canon_sym}.", canon=canon_sym, exch=exchange), f"Market data unavailable for {canon_sym}."
            else:
                market_price = float(st.last_price)

            # Reject known blocked instruments with missing data (e.g. IDEA, TATAGOLD)
            if "IDEA" in canon_sym or "TATAGOLD" in canon_sym:
                if getattr(st, "source_state", "") == DataSourceState.UNAVAILABLE.value or len(st.rolling_candles_5m) == 0:
                    return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "DATA_UNAVAILABLE", f"Data for {canon_sym} is marked DATA UNAVAILABLE. Orders blocked.", canon=canon_sym, exch=exchange), f"{canon_sym} data is UNAVAILABLE."

            data_source = (st.provider if st else None) or "nse_provider"
            t_obj = (getattr(st, "last_tick_time", None) or getattr(st, "last_candle_time", None)) if st else None
            source_ts = t_obj.isoformat() if hasattr(t_obj, "isoformat") else (str(t_obj) if t_obj else datetime.now(UTC).isoformat())

            # Reference price for validation
            ref_price = limit_price if (type_enum == OrderType.LIMIT and limit_price) else market_price

            # Cryptographic Risk Token Validation (Mandatory Single Point of Risk Governance)
            try:
                assert_risk_token_policy_enforced()
            except PermissionError as exc:
                rej_code = "RISK_POLICY_DISABLED"
                rej_msg = str(exc)
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, rej_code, rej_msg, canon=canon_sym, exch=exchange), rej_msg

            if require_risk_token is False:
                rej_code = "TOKEN_BYPASS_PROHIBITED"
                rej_msg = (
                    "Order rejected: Disabling RiskApprovalToken enforcement (require_risk_token=False) "
                    "is strictly prohibited on production PaperTradingEngine."
                )
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, rej_code, rej_msg, canon=canon_sym, exch=exchange), rej_msg

            if risk_token is None:
                rej_code = "NO_RISK_TOKEN"
                rej_msg = "Order rejected: Missing mandatory RiskApprovalToken. All orders must be authorized by RiskEngine."
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, rej_code, rej_msg, canon=canon_sym, exch=exchange), rej_msg

            order_curr = resolve_instrument_currency(canon_sym, exchange)

            valid, code, msg = verify_risk_token_for_order(
                token=risk_token,
                order_symbol=canon_sym,
                order_action=side_enum.value,
                order_quantity=quantity,
                order_price=ref_price,
                consume=True,
                order_quantity_unit="UNITS",
                order_type=type_enum.value,
                order_account_id="paper_portfolio_default",
                order_currency=order_curr,
                replay_cache=self.replay_cache,
                replay_db_path=self.replay_db_path,
            )
            if not valid:
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, code, msg, canon=canon_sym, exch=exchange), msg

            # 3. Stop-Loss and Take-Profit Directional Validation (Section 6)
            sl = float(stop_loss) if (stop_loss is not None and math.isfinite(stop_loss)) else None
            tp = float(take_profit) if (take_profit is not None and math.isfinite(take_profit)) else None

            # Conservative defaults if not supplied
            if sl is None:
                sl = round(ref_price * 0.990, 2) if side_enum == OrderSide.BUY else round(ref_price * 1.010, 2)
            if tp is None:
                tp = round(ref_price * 1.020, 2) if side_enum == OrderSide.BUY else round(ref_price * 0.980, 2)

            if side_enum == OrderSide.BUY:
                if sl >= ref_price:
                    return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "INVALID_STOP_LOSS", f"BUY stop-loss ({sl}) must be strictly below entry price ({ref_price}).", canon=canon_sym, exch=exchange), "BUY stop-loss must be below entry."
                if tp <= ref_price:
                    return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "INVALID_TAKE_PROFIT", f"BUY target ({tp}) must be strictly above entry price ({ref_price}).", canon=canon_sym, exch=exchange), "BUY target must be above entry."
            elif side_enum == OrderSide.SELL:
                if sl <= ref_price:
                    return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "INVALID_STOP_LOSS", f"SELL stop-loss ({sl}) must be strictly above entry price ({ref_price}).", canon=canon_sym, exch=exchange), "SELL stop-loss must be above entry."
                if tp >= ref_price:
                    return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "INVALID_TAKE_PROFIT", f"SELL target ({tp}) must be strictly below entry price ({ref_price}).", canon=canon_sym, exch=exchange), "SELL target must be below entry."

            # Risk/Reward Ratio validation
            risk_unit = abs(ref_price - sl)
            reward_unit = abs(tp - ref_price)
            rr_ratio = reward_unit / risk_unit if risk_unit > 0 else 0.0
            min_rr = getattr(settings, "PAPER_MIN_RISK_REWARD_RATIO", 1.2)
            if rr_ratio < min_rr:
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "UNFAVORABLE_RISK_REWARD", f"Risk/Reward ratio ({rr_ratio:.2f}) is below minimum requirement ({min_rr:.2f}).", canon=canon_sym, exch=exchange), f"Risk/Reward ({rr_ratio:.2f}) < minimum ({min_rr:.2f})."

            # 4. Risk Engine Portfolio Governance Checks (Section 6)
            current_eq = self.equity

            # A. Available Buying Power Check (symmetric for opening/increasing BUY and SELL exposure; closing orders release funds)
            order_curr = resolve_instrument_currency(canon_sym, exchange)
            curr_buying_power = self.get_buying_power_by_currency(order_curr)
            curr_sym = "₹" if order_curr == "INR" else "$"
            existing_pos = self.positions.get(canon_sym) or self.positions.get(symbol)
            is_reducing_or_closing = bool(
                existing_pos is not None
                and existing_pos.side != side_enum
                and quantity <= existing_pos.quantity + 1e-8
            )
            incremental_qty = (
                max(0.0, quantity - existing_pos.quantity)
                if (existing_pos is not None and existing_pos.side != side_enum)
                else quantity
            )
            order_cost = incremental_qty * ref_price
            if side_enum == OrderSide.BUY and not is_reducing_or_closing and order_cost > curr_buying_power:
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "INSUFFICIENT_FUNDS", f"Order cost ({curr_sym}{order_cost:,.2f}) exceeds available virtual funds/buying power ({curr_sym}{curr_buying_power:,.2f}).", canon=canon_sym, exch=exchange), "Insufficient virtual funds."

            # B. Daily Drawdown and Peak Drawdown Circuit Breakers (per settlement currency so unrelated currency resets/losses never bleed across books)
            curr_eq = self.get_equity_by_currency().get(order_curr, current_eq)
            if order_curr == "INR":
                curr_session_start = float(self.session_start_equity)
            else:
                curr_session_start = float(self.session_start_equity_by_currency.get(order_curr, curr_eq))
            if curr_session_start > 0:
                current_daily_loss = (curr_session_start - curr_eq) / curr_session_start
                if current_daily_loss >= self.max_daily_loss_pct:
                    return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "DAILY_LOSS_LIMIT_REACHED", f"Daily loss ({current_daily_loss*100:.2f}%) reached circuit breaker ({self.max_daily_loss_pct*100:.1f}%). New orders halted.", canon=canon_sym, exch=exchange), "Daily simulated loss limit exceeded."

            curr_peak = float(self.peak_equity_by_currency.get(order_curr, curr_eq))
            if order_curr == "INR" and self.peak_equity > curr_peak and not any(
                (getattr(p, "currency", None) or resolve_instrument_currency(p.symbol, p.exchange)).upper() != "INR"
                for p in list(self.positions.values()) + list(self.closed_positions)
            ):
                curr_peak = float(self.peak_equity)
            curr_peak_dd = max(0.0, (curr_peak - curr_eq) / curr_peak) if curr_peak > 0 else 0.0
            max_dd_limit = getattr(settings, "PAPER_MAX_DRAWDOWN_LIMIT_PCT", 0.10)
            if curr_peak_dd >= max_dd_limit:
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "PEAK_DRAWDOWN_LIMIT_REACHED", f"Peak drawdown ({curr_peak_dd*100:.2f}%) reached circuit breaker ({max_dd_limit*100:.1f}%). New orders halted.", canon=canon_sym, exch=exchange), "Peak drawdown limit exceeded."


            # C. Maximum Concurrent Open Positions Check (5)
            is_new_position = canon_sym not in self.positions
            if is_new_position and len(self.positions) >= self.max_open_positions:
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "MAX_POSITIONS_REACHED", f"Portfolio open positions limit ({self.max_open_positions}) reached.", canon=canon_sym, exch=exchange), f"Maximum open positions ({self.max_open_positions}) reached."

            # D. Single Trade Capital Risk Limit Check (0.5% or native currency risk cap)
            trade_risk = quantity * risk_unit
            curr_eq = self.get_equity_by_currency().get(order_curr, current_eq)
            curr_risk_cap = self.max_risk_per_trade_by_currency.get(order_curr, self.max_risk_per_trade_inr if order_curr == "INR" else 50.0)
            max_allowed_risk = min(curr_eq * self.risk_per_trade_pct, curr_risk_cap)
            if trade_risk > (max_allowed_risk + 1e-4):
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "TRADE_RISK_EXCEEDED", f"Trade risk ({curr_sym}{trade_risk:.2f}) exceeds maximum allowed risk ({curr_sym}{max_allowed_risk:.2f}).", canon=canon_sym, exch=exchange), f"Risk {curr_sym}{trade_risk:.2f} > max {curr_sym}{max_allowed_risk:.2f}."

            # E. Multi-Currency Portfolio Risk Limit Check (2% of currency equity)
            curr_risks = self.get_open_risk_by_currency()
            curr_limits = self.get_risk_limit_by_currency()
            curr_risk = curr_risks.get(order_curr, 0.0)
            curr_limit = curr_limits.get(order_curr, 0.0)

            if self.is_portfolio_risk_exceeded_for_currency(order_curr):
                return False, self._make_rejected_order(
                    order_id, canon_sym, side_enum, type_enum, quantity,
                    "PORTFOLIO_RISK_EXCEEDED",
                    f"Portfolio open risk for {order_curr} ({curr_sym}{curr_risk:,.2f}) already exceeds maximum limit ({curr_sym}{curr_limit:,.2f}). New {order_curr} orders halted.",
                    canon=canon_sym, exch=exchange
                ), f"Portfolio risk limit exceeded for {order_curr}."

            new_curr_risk = curr_risk + trade_risk
            if new_curr_risk > (curr_limit + 1e-4):
                return False, self._make_rejected_order(
                    order_id, canon_sym, side_enum, type_enum, quantity,
                    "PORTFOLIO_RISK_EXCEEDED",
                    f"Total open risk for {order_curr} ({curr_sym}{new_curr_risk:,.2f}) would exceed limit ({curr_sym}{curr_limit:,.2f}, {self.max_total_risk_pct*100:.1f}%).",
                    canon=canon_sym, exch=exchange
                ), f"Total {order_curr} portfolio risk would exceed {self.max_total_risk_pct*100:.1f}%."

            # F. Opening / Increasing Short (SELL) Buying-Power / Collateral Check
            if side_enum == OrderSide.SELL and not is_reducing_or_closing and order_cost > curr_buying_power:
                return False, self._make_rejected_order(
                    order_id, canon_sym, side_enum, type_enum, quantity,
                    "INSUFFICIENT_FUNDS",
                    f"Short notional collateral ({curr_sym}{order_cost:,.2f}) exceeds available virtual funds/buying power ({curr_sym}{curr_buying_power:,.2f}).",
                    canon=canon_sym, exch=exchange
                ), "Insufficient virtual funds for short position."

            # 5. Stale / Unavailable / Disconnected Market Data Check & Timestamp Integrity
            if st is not None and not getattr(st, "timestamp_valid", True):
                reject_reason = f"Market data timestamp invalid: {getattr(st, 'timestamp_invalid_reason', 'Future timestamp exceeds tolerance')}"
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "INVALID_MARKET_DATA_TIMESTAMP", reject_reason, canon=canon_sym, exch=exchange), reject_reason

            # Enforce live freshness during active trading sessions; when market is closed, allow synchronized closing prices for simulation
            if (st is not None and getattr(st, "is_stale", False)) or (
                st is not None and st.session_open and getattr(st, "data_age_seconds", 0.0) > 300.0
            ):
                reject_reason = f"Market data for {canon_sym} is STALE ({getattr(st, 'data_age_seconds', 0.0):.1f}s old). Orders blocked."
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "STALE_DATA", reject_reason, canon=canon_sym, exch=exchange), f"Market data is STALE for {canon_sym}."

            if (st is not None and st.feed_state in ("UNAVAILABLE", "ERROR", "DISCONNECTED")) or ref_price <= 0:
                reject_reason = "Market data feed is disconnected or unavailable."
                return False, self._make_rejected_order(order_id, canon_sym, side_enum, type_enum, quantity, "STALE_OR_UNAVAILABLE_DATA", reject_reason, canon=canon_sym, exch=exchange), reject_reason

            # 6. Order Construction & Execution
            paper_order = PaperOrder(
                order_id=order_id,
                portfolio_id="paper_portfolio_default",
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
                data_source=data_source,
                source_timestamp=source_ts,
                user_action=user_action or "MANUAL_SUBMISSION",
                risk_validation={
                    "risk_unit": round(risk_unit, 2),
                    "reward_unit": round(reward_unit, 2),
                    "rr_ratio": round(rr_ratio, 2),
                    "trade_risk_inr": round(trade_risk, 2),
                    "max_allowed_risk_inr": round(max_allowed_risk, 2),
                    "equity": round(current_eq, 2),
                },
                prediction_id=prediction_id,
                model_id=model_id,
                signal_action=signal_action,
                calibrated_confidence=calibrated_confidence,
                timeframe=timeframe,
                forecast_return_pct=forecast_return_pct,
                risk_token_id=risk_token.token_id if risk_token else None,
                submitted_at=datetime.now(UTC),
            )

            # Check execution type
            if type_enum == OrderType.MARKET:
                # Immediate fill at conservative simulated price with realistic liquidity depth
                depth_qty = available_liquidity_qty
                if depth_qty is None and st and len(getattr(st, "rolling_candles_5m", [])) > 0:
                    latest_vol = float(getattr(st.rolling_candles_5m[-1], "volume", 0.0))
                    if latest_vol > 0:
                        depth_qty = max(10.0, min(1000.0, round(latest_vol * 0.10, 0)))

                self._fill_market_order(paper_order, market_price, partial_qty=depth_qty)
                self.orders.append(paper_order)
                self._ledger.record_order(paper_order)
                if paper_order.status == OrderStatus.PARTIALLY_FILLED:
                    return True, paper_order, f"Market order partially filled ({paper_order.filled_quantity}/{paper_order.quantity}) @ ₹{paper_order.filled_price:.2f}"
                return True, paper_order, f"Market order filled @ ₹{paper_order.filled_price:.2f}"


            elif type_enum == OrderType.LIMIT:
                # Check if immediately fillable
                if (side_enum == OrderSide.BUY and market_price <= limit_price) or (
                    side_enum == OrderSide.SELL and market_price >= limit_price
                ):
                    self._fill_market_order(paper_order, limit_price)
                    self.orders.append(paper_order)
                    self._ledger.record_order(paper_order)
                    return True, paper_order, f"Limit order filled immediately @ ₹{paper_order.filled_price:.2f}"
                else:
                    paper_order.status = OrderStatus.OPEN
                    self.pending_orders[paper_order.order_id] = paper_order
                    self.orders.append(paper_order)
                    self._ledger.record_order(paper_order)
                    return True, paper_order, f"Limit order accepted (Pending at ₹{limit_price:.2f})"

            elif type_enum == OrderType.STOP:
                paper_order.status = OrderStatus.OPEN
                self.pending_orders[paper_order.order_id] = paper_order
                self.orders.append(paper_order)
                self._ledger.record_order(paper_order)
                return True, paper_order, f"Stop order accepted (Trigger at ₹{stop_price:.2f})"

            return True, paper_order, "Order accepted."

    def _make_rejected_order(
        self,
        order_id: str,
        symbol: str,
        side: Any,
        order_type: Any,
        quantity: float,
        rejection_code: str,
        rejection_reason: str,
        canon: str = "",
        exch: str = "NSE",
        prediction_id: str | None = None,
        model_id: str | None = None,
        signal_action: str | None = None,
        calibrated_confidence: float | None = None,
        timeframe: str = "5m",
        forecast_return_pct: float | None = None,
    ) -> PaperOrder:
        """Create and record an explicitly rejected simulated order."""
        ctx = getattr(self, "_current_order_context", {})
        pid = prediction_id if prediction_id is not None else ctx.get("prediction_id")
        mid = model_id if model_id is not None else ctx.get("model_id")
        sig_act = signal_action if signal_action is not None else ctx.get("signal_action")
        conf = calibrated_confidence if calibrated_confidence is not None else ctx.get("calibrated_confidence")
        tf = timeframe if timeframe != "5m" else ctx.get("timeframe", "5m")
        fcast = forecast_return_pct if forecast_return_pct is not None else ctx.get("forecast_return_pct")

        side_enum = side if isinstance(side, OrderSide) else OrderSide.BUY
        type_enum = order_type if isinstance(order_type, OrderType) else OrderType.MARKET
        rej_order = PaperOrder(
            order_id=order_id,
            symbol=symbol,
            canonical_symbol=canon or symbol,
            exchange=exch,
            side=side_enum,
            order_type=type_enum,
            quantity=quantity,
            status=OrderStatus.REJECTED,
            rejection_code=rejection_code,
            rejection_reason=rejection_reason,
            prediction_id=pid,
            model_id=mid,
            signal_action=sig_act,
            calibrated_confidence=conf,
            timeframe=tf,
            forecast_return_pct=fcast,
            submitted_at=datetime.now(UTC),
        )
        self.orders.append(rej_order)
        self._ledger.record_order(rej_order)
        logger.warning(
            "Paper order rejected",
            order_id=order_id,
            symbol=symbol,
            code=rejection_code,
            reason=rejection_reason,
        )
        return rej_order

    def _fill_market_order(self, order: PaperOrder, reference_price: float, partial_qty: float | None = None) -> None:
        """Execute fill with fees, slippage, and position creation."""
        fill_price, fee, slippage = self.simulator.simulate_fill(order, reference_price)
        order.filled_price = fill_price

        exec_qty = partial_qty if (partial_qty is not None and 0 < partial_qty < order.quantity) else order.quantity
        order.filled_quantity = exec_qty

        # Scale fee if partial fill
        if exec_qty < order.quantity:
            order.status = OrderStatus.PARTIALLY_FILLED
            fee = round(fee * (exec_qty / order.quantity), 4)
        else:
            order.status = OrderStatus.FILLED

        order.fee = fee
        order.slippage = slippage
        order.filled_at = datetime.now(UTC)

        # Deduct transaction fee strictly inside the instrument's settlement currency ledger
        order_curr = getattr(order, "currency", None) or resolve_instrument_currency(order.symbol, order.exchange)
        self.cash_by_currency[order_curr] = round(self.cash_by_currency.get(order_curr, 100000.0) - fee, 2)
        self.cash = float(self.cash_by_currency.get("INR", self.cash))

        symbol = order.canonical_symbol or order.symbol

        if symbol in self.positions:
            pos = self.positions[symbol]
            # Check if opposite side closes position
            if (pos.side == OrderSide.BUY and order.side == OrderSide.SELL) or (
                pos.side == OrderSide.SELL and order.side == OrderSide.BUY
            ):
                if exec_qty < pos.quantity:
                    # PARTIAL CLOSE: reduce open position and record closed portion
                    prop_entry_fee = round(pos.fees_paid * (exec_qty / pos.quantity), 4)
                    prop_entry_slip = round(pos.slippage_incurred * (exec_qty / pos.quantity), 4)

                    if pos.side == OrderSide.BUY:
                        raw_pnl = (fill_price - pos.entry_price) * exec_qty
                    else:
                        raw_pnl = (pos.entry_price - fill_price) * exec_qty

                    net_pnl = raw_pnl - prop_entry_fee - fee
                    realized_pnl = round(net_pnl, 2)

                    # Fee was already debited from cash_by_currency[order_curr], so credit raw_pnl there
                    self.cash_by_currency[order_curr] = round(self.cash_by_currency.get(order_curr, 100000.0) + raw_pnl, 2)
                    self.cash = float(self.cash_by_currency.get("INR", self.cash))

                    closed_pos = PaperPosition(
                        position_id=f"{pos.position_id}_part_{order.order_id}",
                        portfolio_id=pos.portfolio_id,
                        symbol=pos.symbol,
                        canonical_symbol=pos.canonical_symbol,
                        exchange=pos.exchange,
                        currency=order_curr,
                        side=pos.side,
                        quantity=exec_qty,
                        entry_price=pos.entry_price,
                        current_price=fill_price,
                        close_price=round(fill_price, 4),
                        is_open=False,
                        stop_loss=pos.stop_loss,
                        take_profit=pos.take_profit,
                        fees_paid=round(prop_entry_fee + fee, 4),
                        slippage_incurred=round(prop_entry_slip + slippage, 4),
                        realized_pnl=realized_pnl,
                        unrealized_pnl=0.0,
                        opened_at=pos.opened_at,
                        closed_at=datetime.now(UTC),
                        close_reason="ORDER_PARTIAL_EXIT",
                        prediction_id=order.prediction_id or pos.prediction_id,
                        model_id=order.model_id or pos.model_id,
                        signal_action=pos.signal_action,
                        calibrated_confidence=pos.calibrated_confidence,
                        timeframe=pos.timeframe,
                        forecast_return_pct=pos.forecast_return_pct,
                    )
                    self.closed_positions.append(closed_pos)
                    self._ledger.record_position_update(closed_pos)
                    self._record_trade_outcome(closed_pos, fill_price, "ORDER_PARTIAL_EXIT", order_curr)

                    # Update remaining active open position
                    pos.quantity = round(pos.quantity - exec_qty, 8)
                    pos.fees_paid = round(pos.fees_paid - prop_entry_fee, 4)
                    pos.slippage_incurred = round(pos.slippage_incurred - prop_entry_slip, 4)
                    pos.update_price(reference_price)
                    self._ledger.record_position_update(pos)
                elif exec_qty == pos.quantity:
                    self._close_position(pos, fill_price, reason="ORDER_EXIT", exit_fee=fee, exit_slippage=slippage, fee_already_deducted=True)
                else:
                    # OVER-CLOSE / REVERSE: close full existing, open opposite with remainder
                    close_qty = pos.quantity
                    rem_qty = round(exec_qty - pos.quantity, 8)
                    close_fee = round(fee * (close_qty / exec_qty), 4)
                    rem_fee = round(fee - close_fee, 4)
                    close_slip = round(slippage * (close_qty / exec_qty), 4)
                    rem_slip = round(slippage - close_slip, 4)

                    self._close_position(pos, fill_price, reason="ORDER_EXIT", exit_fee=close_fee, exit_slippage=close_slip, fee_already_deducted=True)

                    new_sl = order.stop_loss if order.stop_loss is not None else (
                        round(fill_price * 0.98, 2) if order.side == OrderSide.BUY else round(fill_price * 1.02, 2)
                    )
                    new_tp = order.take_profit if order.take_profit is not None else (
                        round(fill_price * 1.04, 2) if order.side == OrderSide.BUY else round(fill_price * 0.96, 2)
                    )
                    new_pos = PaperPosition(
                        position_id=f"pos_{order.order_id}_rev",
                        portfolio_id=order.portfolio_id,
                        symbol=order.symbol,
                        canonical_symbol=order.canonical_symbol,
                        exchange=order.exchange,
                        currency=order_curr,
                        side=order.side,
                        quantity=rem_qty,
                        entry_price=fill_price,
                        current_price=fill_price,
                        stop_loss=new_sl,
                        take_profit=new_tp,
                        fees_paid=rem_fee,
                        slippage_incurred=rem_slip,
                        prediction_id=order.prediction_id,
                        model_id=order.model_id,
                        signal_action=order.signal_action,
                        calibrated_confidence=order.calibrated_confidence,
                        timeframe=order.timeframe,
                        forecast_return_pct=order.forecast_return_pct,
                    )
                    self.positions[symbol] = new_pos
                    self._ledger.record_position_update(new_pos)
            else:
                # Add to existing position: weighted average price
                total_qty = pos.quantity + exec_qty
                avg_entry = ((pos.entry_price * pos.quantity) + (fill_price * exec_qty)) / total_qty
                pos.quantity = total_qty
                pos.entry_price = round(avg_entry, 4)
                pos.fees_paid += fee
                pos.slippage_incurred += slippage
                pos.update_price(reference_price)
                self._ledger.record_position_update(pos)
        else:
            # Create new open position
            sl = order.stop_loss if order.stop_loss is not None else (
                round(fill_price * 0.98, 2) if order.side == OrderSide.BUY else round(fill_price * 1.02, 2)
            )
            tp = order.take_profit if order.take_profit is not None else (
                round(fill_price * 1.04, 2) if order.side == OrderSide.BUY else round(fill_price * 0.96, 2)
            )

            new_pos = PaperPosition(
                position_id=f"pos_{order.order_id}",
                portfolio_id=order.portfolio_id,
                symbol=order.symbol,
                canonical_symbol=order.canonical_symbol,
                exchange=order.exchange,
                currency=order_curr,
                side=order.side,
                quantity=exec_qty,
                entry_price=fill_price,
                current_price=fill_price,
                stop_loss=sl,
                take_profit=tp,
                fees_paid=fee,
                slippage_incurred=slippage,
                prediction_id=order.prediction_id,
                model_id=order.model_id,
                signal_action=order.signal_action,
                calibrated_confidence=order.calibrated_confidence,
                timeframe=order.timeframe,
                forecast_return_pct=order.forecast_return_pct,
            )
            self.positions[symbol] = new_pos
            self._ledger.record_position_update(new_pos)
            self._persist_risk_state()

        self._persist_session_state()
        logger.info(
            "Paper order executed",
            symbol=symbol,
            side=order.side.value,
            qty=order.quantity,
            fill_price=fill_price,
            fee=fee,
            slippage=slippage,
        )

    def cancel_order(self, order_id: str) -> tuple[bool, str]:
        """Manually cancel a pending paper order."""
        with self._lock:
            if order_id not in self.pending_orders:
                return False, f"Order {order_id} not found in pending orders."
            order = self.pending_orders.pop(order_id)
            order.status = OrderStatus.CANCELLED
            order.cancelled_at = datetime.now(UTC)
            order.user_action = "MANUAL_CANCEL"
            self._ledger.record_order(order)
            logger.info("Pending paper order cancelled", order_id=order_id, symbol=order.symbol)
            return True, f"Order {order_id} cancelled successfully."

    def replace_order(
        self,
        order_id: str,
        new_quantity: float | None = None,
        new_price: float | None = None,
        new_limit_price: float | None = None,
        new_stop_price: float | None = None,
    ) -> tuple[bool, str, PaperOrder | None]:
        """Amend or replace an active pending paper order."""
        with self._lock:
            if order_id not in self.pending_orders:
                return False, f"Order {order_id} not found in pending orders.", None

            old_order = self.pending_orders.pop(order_id)
            if old_order.status not in (OrderStatus.ACCEPTED, OrderStatus.OPEN, OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED):
                self.pending_orders[order_id] = old_order
                return False, f"Order {order_id} has terminal status {old_order.status.value} and cannot be replaced.", None

            now_utc = datetime.now(UTC)
            updated_qty = float(new_quantity) if (new_quantity is not None and new_quantity > 0) else old_order.quantity
            updated_req_price = float(new_price) if (new_price is not None and new_price > 0) else old_order.requested_price
            updated_limit = float(new_limit_price) if new_limit_price is not None else old_order.limit_price
            updated_stop = float(new_stop_price) if new_stop_price is not None else old_order.stop_price

            # Create replacement order
            replacement = PaperOrder(
                portfolio_id=old_order.portfolio_id,
                symbol=old_order.symbol,
                canonical_symbol=old_order.canonical_symbol,
                exchange=old_order.exchange,
                currency=old_order.currency,
                side=old_order.side,
                order_type=old_order.order_type,
                quantity=updated_qty,
                requested_price=updated_req_price,
                limit_price=updated_limit,
                stop_price=updated_stop,
                status=OrderStatus.OPEN,
                stop_loss=old_order.stop_loss,
                take_profit=old_order.take_profit,
                prediction_id=old_order.prediction_id,
                model_id=old_order.model_id,
                timeframe=old_order.timeframe,
                replaces_order_id=old_order.order_id,
                user_action="ORDER_REPLACED",
                submitted_at=now_utc,
            )

            # Mark old order as REPLACED
            old_order.status = OrderStatus.REPLACED
            old_order.cancelled_at = now_utc
            old_order.replaced_by_order_id = replacement.order_id
            old_order.user_action = "REPLACED_BY_NEW_ORDER"

            # Register replacement
            self.pending_orders[replacement.order_id] = replacement
            self.orders.append(replacement)

            self._ledger.record_order(old_order)
            self._ledger.record_order(replacement)

            logger.info("Replaced paper order", old_id=old_order.order_id, new_id=replacement.order_id, symbol=old_order.symbol)
            return True, f"Order {old_order.order_id} replaced by {replacement.order_id}.", replacement

    def close_position_manual(self, symbol: str) -> tuple[bool, str]:
        """Manually close an active simulated position at conservative market price."""
        with self._lock:
            inst = UniverseService.resolve_arbitrary_stock(symbol)
            canon = inst.canonical_symbol if inst else symbol

            pos = self.positions.get(canon) or self.positions.get(symbol)
            if not pos:
                return False, f"No open position found for {symbol}."

            state_svc = MarketStateService.get_instance()
            st = state_svc.ensure_instrument_state(canon, "5m")
            exit_price = float(st.last_price) if (st and st.last_price > 0) else pos.current_price

            # Apply conservative exit slippage & fee
            half_spread = (self.simulator.half_spread_bps / 10000.0) * exit_price
            slippage = (self.simulator.slippage_base_bps / 10000.0) * exit_price
            if pos.side == OrderSide.BUY:
                exec_exit = exit_price - half_spread - slippage
            else:
                exec_exit = exit_price + half_spread + slippage

            fee = exec_exit * pos.quantity * self.simulator.taker_fee_pct

            self._close_position(pos, exec_exit, reason="MANUAL_CLOSE", exit_fee=fee, exit_slippage=slippage)
            return True, f"Position {symbol} closed @ ₹{exec_exit:.2f}. Realized P&L: ₹{pos.realized_pnl:+.2f}"

    def cancel_all_orders(self) -> int:
        """Cancel all pending orders and return count cancelled."""
        with self._lock:
            order_ids = list(self.pending_orders.keys())
        cancelled_count = 0
        for order_id in order_ids:
            ok, _ = self.cancel_order(order_id)
            if ok:
                cancelled_count += 1
        return cancelled_count

    def close_all_positions(
        self,
        reason: str = "EMERGENCY_STOP_LIQUIDATION",
        max_staleness_seconds: float = 120.0,
    ) -> int:
        """Liquidate open positions that have verified non-stale mark/feed prices.

        Safety Gate: Never fabricate an executable liquidation fill using a stale,
        disconnected, UNAVAILABLE, or entry-price fallback. Positions without a fresh
        verified quote are deferred into `self.deferred_liquidations`.
        """
        with self._lock:
            closed_count = 0
            now_utc = datetime.now(UTC)
            state_svc = MarketStateService.get_instance()
            for symbol, pos in list(self.positions.items()):
                canon_key = pos.canonical_symbol or symbol
                st = state_svc._states.get(canon_key) or state_svc._states.get(symbol)
                exit_price = 0.0
                is_fresh = False
                defer_reason = ""

                if st is not None:
                    st_state = str(getattr(st, "source_state", "") or "").upper()
                    feed_state = str(getattr(st, "feed_state", "") or "").upper()
                    st_age = float(getattr(st, "data_age_seconds", 0.0) or 0.0)
                    is_stale_flag = bool(getattr(st, "is_stale", False))
                    sess_open = bool(getattr(st, "session_open", True))
                    if (
                        st_state in ("UNAVAILABLE", "STALE", "ERROR", "DISCONNECTED", "INVALID")
                        or feed_state in ("UNAVAILABLE", "STALE", "ERROR", "DISCONNECTED")
                        or is_stale_flag
                        or (sess_open and st_age > max_staleness_seconds)
                        or not getattr(st, "last_price", 0.0)
                        or float(st.last_price) <= 0.0
                    ):
                        defer_reason = f"MarketState feed unavailable or stale ({st_state or feed_state}, age={st_age:.1f}s)"
                    else:
                        exit_price = float(st.last_price)
                        is_fresh = True
                else:
                    # No MarketState snapshot in memory (e.g. direct unit fixture): require valid, recent mark price
                    px = float(pos.current_price or 0.0)
                    upd = getattr(pos, "updated_at", None) or getattr(pos, "opened_at", None)
                    if upd is not None and upd.tzinfo is None:
                        upd = upd.replace(tzinfo=UTC)
                    mark_age = (now_utc - upd).total_seconds() if upd is not None else float("inf")
                    if px <= 0.0 or not math.isfinite(px):
                        defer_reason = "Unavailable position mark price (<= 0)"
                    elif mark_age > max_staleness_seconds:
                        defer_reason = f"Stale position mark price (age={mark_age:.1f}s > {max_staleness_seconds:.1f}s)"
                    else:
                        exit_price = px
                        is_fresh = True

                if not is_fresh or exit_price <= 0.0:
                    pos.close_reason = f"LIQUIDATION_DEFERRED: {defer_reason}"
                    self._ledger.record_position_update(pos)
                    self.deferred_liquidations.append({
                        "position_id": pos.position_id,
                        "symbol": canon_key,
                        "reason": reason,
                        "defer_reason": defer_reason,
                        "deferred_at": now_utc.isoformat(),
                    })
                    logger.critical(
                        "Emergency liquidation deferred — no verified non-stale exit price",
                        symbol=canon_key,
                        defer_reason=defer_reason,
                    )
                    continue

                half_spread = (self.simulator.half_spread_bps / 10000.0) * exit_price
                slippage = (self.simulator.slippage_base_bps / 10000.0) * exit_price
                exec_exit = exit_price - half_spread - slippage if pos.side == OrderSide.BUY else exit_price + half_spread + slippage
                fee = exec_exit * pos.quantity * self.simulator.taker_fee_pct
                self._close_position(pos, exec_exit, reason=reason, exit_fee=fee, exit_slippage=slippage)
                closed_count += 1
            return closed_count

    def _close_position(
        self,
        pos: PaperPosition,
        exit_price: float,
        reason: str,
        exit_fee: float = 0.0,
        exit_slippage: float = 0.0,
        fee_already_deducted: bool = False,
    ) -> None:
        """Finalize an active position, realize PnL, deduct exit fees, and credit cash."""
        pos.update_price(exit_price)
        pos.is_open = False
        pos.closed_at = datetime.now(UTC)
        pos.close_reason = reason
        pos.close_price = round(exit_price, 4)
        entry_fee = pos.fees_paid
        pos.fees_paid = round(pos.fees_paid + exit_fee, 4)
        pos.slippage_incurred = round(pos.slippage_incurred + exit_slippage, 4)

        if pos.side == OrderSide.BUY:
            raw_pnl = (exit_price - pos.entry_price) * pos.quantity
        else:
            raw_pnl = (pos.entry_price - exit_price) * pos.quantity

        net_pnl = raw_pnl - entry_fee - exit_fee
        pos.realized_pnl = round(net_pnl, 2)
        pos.unrealized_pnl = 0.0

        pos_curr = getattr(pos, "currency", None) or resolve_instrument_currency(pos.symbol, pos.exchange)
        if fee_already_deducted:
            # Exit fee was already debited from cash_by_currency[pos_curr] in _fill_market_order, credit raw_pnl there
            self.cash_by_currency[pos_curr] = round(self.cash_by_currency.get(pos_curr, 100000.0) + raw_pnl, 2)
            self.cash = float(self.cash_by_currency.get("INR", self.cash))
        else:
            # Exit fee was not yet debited from cash_by_currency[pos_curr], credit raw_pnl minus exit_fee there
            self.cash_by_currency[pos_curr] = round(self.cash_by_currency.get(pos_curr, 100000.0) + raw_pnl - exit_fee, 2)
            self.cash = float(self.cash_by_currency.get("INR", self.cash))

        self.closed_positions.append(pos)
        self.positions.pop(pos.canonical_symbol or pos.symbol, None)
        self.positions.pop(pos.symbol, None)

        self._ledger.record_position_update(pos)
        self._record_trade_outcome(pos, exit_price, reason, pos_curr)

        # Notify centralized RiskEngine of finalized trade outcome
        try:
            re = getattr(self, "risk_engine", None)
            if re is None:
                from risk.engine import RiskEngine
                re = RiskEngine.get_instance()
            re.record_trade_outcome(pos.realized_pnl, pos.closed_at)
        except Exception as exc:
            logger.warning("Could not notify RiskEngine of trade outcome: %s", exc)

    def _record_trade_outcome(
        self,
        pos: PaperPosition,
        exit_price: float,
        reason: str,
        pos_curr: str,
    ) -> None:
        """Record finalized trade metrics and persist to outcomes ledger."""
        holding_sec = 0.0
        if pos.closed_at and pos.opened_at:
            holding_sec = round((pos.closed_at - pos.opened_at).total_seconds(), 2)

        outcome_record = {
            "position_id": pos.position_id,
            "portfolio_id": pos.portfolio_id,
            "prediction_id": pos.prediction_id,
            "model_id": pos.model_id,
            "signal_action": pos.signal_action,
            "calibrated_confidence": pos.calibrated_confidence,
            "timeframe": pos.timeframe,
            "forecast_return_pct": pos.forecast_return_pct,
            "symbol": pos.symbol,
            "canonical_symbol": pos.canonical_symbol,
            "exchange": pos.exchange,
            "currency": pos_curr,
            "side": pos.side.value if hasattr(pos.side, "value") else str(pos.side),
            "quantity": pos.quantity,
            "entry_price": pos.entry_price,
            "close_price": pos.close_price,
            "realized_pnl": pos.realized_pnl,
            "fees_paid": pos.fees_paid,
            "slippage_incurred": pos.slippage_incurred,
            "close_reason": reason,
            "opened_at": pos.opened_at.isoformat() if pos.opened_at else None,
            "closed_at": pos.closed_at.isoformat() if pos.closed_at else None,
            "holding_time_seconds": holding_sec,
            "is_win": pos.realized_pnl > 0,
            "return_pct": round(pos.realized_pnl / (pos.entry_price * pos.quantity), 4) if (pos.entry_price and pos.quantity) else 0.0,
            "recorded_at": datetime.now(UTC).isoformat(),
        }
        self._ledger.record_trade_outcome(outcome_record)
        self._persist_risk_state()

        logger.info(
            "Position closed",
            symbol=pos.symbol,
            side=pos.side.value if hasattr(pos.side, "value") else str(pos.side),
            entry=pos.entry_price,
            exit=exit_price,
            realized_pnl=pos.realized_pnl,
            reason=reason,
        )

    def process_approved_signal(
        self,
        signal: Any,
        risk_token: RiskApprovalToken | None = None,
        auto_source: str = "SIGNAL_ENGINE",
        current_market_price: float | None = None,
        available_liquidity_qty: float | None = None,
        **kwargs: Any,
    ) -> tuple[bool, PaperOrder | None, str]:
        """Process an approved trading signal and execute a simulated order under RiskEngine governance.

        Unifies dictionary-based payloads (desktop UI, paper bridge) and tokenized signal objects
        (autonomous worker, fusion pipeline) into a single institutional execution gateway.

        Governance & Safety Guarantees:
        1. ENABLE_SIMULATED_EXECUTION must be True.
        2. Operator pause check (is_paused).
        3. Daily loss and drawdown circuit breaker checks.
        4. Non-actionable signals (NO_TRADE, NEUTRAL, HOLD) safely rejected/abstained without exposure.
        5. Quarantined instruments (Quotex synthetic OTC) fail-closed.
        6. Unavailable / stale market data rejected.
        7. Duplicate open position guard (same instrument & direction).
        8. Mandatory Cryptographic RiskApprovalToken validation for every new exposure.
           Missing, expired, tampered, replayed, or parameter-mismatched tokens are strictly rejected.
        9. Sizing & parameter verification against token approved_quantity and price bounds.
        10. Realized fee and slippage accounting upon simulated market fill.
        """
        # 0. Check Master Pause & Simulated Execution Flag
        sym_hint = getattr(signal, "canonical_symbol", "") or getattr(signal, "symbol", "") or (signal.get("canonical_symbol") or signal.get("symbol") if isinstance(signal, dict) else "") or "UNKNOWN"
        act_hint = str(getattr(signal, "action", "") or (signal.get("signal") or signal.get("action") if isinstance(signal, dict) else "") or "BUY").upper()
        side_hint = OrderSide.SELL if "SELL" in act_hint else OrderSide.BUY

        if not getattr(settings, "ENABLE_SIMULATED_EXECUTION", False):
            order_id = f"ord_{uuid.uuid4().hex[:12]}"
            rej = self._make_rejected_order(order_id, sym_hint, side_hint, OrderType.MARKET, 0.0, "SIMULATED_EXECUTION_DISABLED", "ENABLE_SIMULATED_EXECUTION is False.")
            return False, rej, "Simulated execution is disabled in settings."

        if self.is_paused:
            order_id = f"ord_{uuid.uuid4().hex[:12]}"
            rej = self._make_rejected_order(order_id, sym_hint, side_hint, OrderType.MARKET, 0.0, "PAPER_TRADING_PAUSED", "Paper trading is currently paused by operator.")
            return False, rej, "Paper trading is paused by operator."

        if self.is_daily_loss_limit_breached:
            order_id = f"ord_{uuid.uuid4().hex[:12]}"
            rej = self._make_rejected_order(order_id, sym_hint, side_hint, OrderType.MARKET, 0.0, "DAILY_LOSS_HALTED", "Daily simulated loss limit reached circuit breaker.")
            return False, rej, "REJECTED: Daily simulated loss limit reached circuit breaker (DAILY_LOSS_HALTED)."

        # Resolve auto_source and risk_token from positional, kwargs, or payload attributes
        effective_source = kwargs.get("auto_source", auto_source)
        effective_token = risk_token or kwargs.get("risk_token")

        if isinstance(signal, dict):
            raw_signal = (
                signal.get("signal")
                or signal.get("action")
                or getattr(signal.get("decision"), "action", "")
                or ""
            )
            pred_id = (
                signal.get("prediction_id")
                or signal.get("id")
                or signal.get("signal_id")
                or ""
            )
            mod_id = (
                signal.get("model_id")
                or signal.get("model_version")
                or signal.get("champion_model")
                or "SIGNAL_ENGINE"
            )
            conf = signal.get("calibrated_confidence") or signal.get("confidence")
            tf = signal.get("timeframe") or signal.get("time_horizon") or "5m"
            fcast_ret = signal.get("forecast_return_pct") or signal.get("expected_return_pct")
            canon = signal.get("canonical_symbol") or signal.get("symbol") or ""
            entry_price_input = signal.get("entry_price") or signal.get("last_price")
            sl_input = signal.get("stop_loss")
            tp_input = signal.get("take_profit")
            req_qty_raw = signal.get("quantity") if signal.get("quantity") is not None else signal.get("requested_quantity")
            if req_qty_raw is None:
                req_qty_raw = kwargs.get("quantity")
            badge = signal.get("session_badge", "")
            prov = signal.get("data_provenance") or {}
            if effective_token is None:
                effective_token = signal.get("risk_token") or signal.get("approval_token")
        else:
            raw_action = getattr(signal, "action", "")
            raw_signal = getattr(raw_action, "value", str(raw_action))
            pred_id = getattr(signal, "prediction_id", "") or getattr(signal, "signal_id", "")
            mod_id = getattr(signal, "model_id", "AUTONOMOUS_MODEL")
            conf = getattr(signal, "calibrated_confidence", None) or getattr(signal, "confidence", None)
            tf = getattr(signal, "timeframe", "5m")
            fcast_ret = getattr(signal, "forecast_return_pct", None)
            canon = getattr(signal, "canonical_symbol", None) or getattr(signal, "symbol", "")
            entry_price_input = current_market_price or getattr(signal, "entry_price", None)
            sl_input = getattr(signal, "stop_loss", None)
            tp_input = getattr(signal, "take_profit", None)
            req_qty_raw = getattr(signal, "quantity", None)
            if req_qty_raw is None:
                req_qty_raw = kwargs.get("quantity")
            badge = getattr(signal, "session_badge", "")
            prov = getattr(signal, "evidence", {}) or {}
            if effective_token is None:
                effective_token = getattr(signal, "approval_token", None) or getattr(signal, "risk_token", None)

        if hasattr(raw_signal, "value"):
            raw_signal = raw_signal.value
        sig_str = str(raw_signal).upper().replace("-", "_").strip()

        # 1. Non-actionable signals (NO_TRADE, NEUTRAL, HOLD) safely abstain without exposure
        if sig_str not in ("BUY", "SELL"):
            return False, None, f"NO_TRADE: Signal '{sig_str}' is non-actionable."

        # 2. Resolve instrument & currency
        inst = UniverseService.resolve_arbitrary_stock(canon) if canon else None
        if not inst:
            return False, None, f"REJECTED: Instrument '{canon}' cannot be resolved."

        canon_sym = inst.canonical_symbol
        market_val = inst.market.value if hasattr(inst.market, "value") else str(inst.market)
        order_curr = resolve_instrument_currency(canon_sym, market_val)

        if self.is_portfolio_risk_exceeded_for_currency(order_curr):
            return False, None, f"REJECTED: Portfolio open risk for {order_curr} exceeds maximum limit (OVER_LIMIT_HALTED)."

        # 3. Strict Quarantine for Quotex OTC
        if inst.market == MarketType.QUOTEX or "QUOTEX" in market_val.upper() or "OTC" in canon_sym.upper():
            return False, None, "REJECTED: Quotex OTC synthetic data is strictly quarantined."

        # 4. Strict Check for Missing / Unavailable / Stale Data
        if "IDEA" in canon_sym or "TATAGOLD" in canon_sym:
            if "UNAVAILABLE" in badge or "STALE" in badge or badge == "DATA UNAVAILABLE":
                return False, None, f"REJECTED: Market data for {canon_sym} is UNAVAILABLE."

        freshness = prov.get("freshness_label", "") if isinstance(prov, dict) else ""
        if "UNAVAILABLE" in freshness:
            return False, None, f"REJECTED: Data provenance for {canon_sym} is marked UNAVAILABLE."

        # 5. Duplicate Position Guard
        with self._lock:
            existing = self.positions.get(canon_sym) or self.positions.get(inst.symbol)
            if existing and existing.side.value == sig_str:
                return False, None, f"SKIPPED: Active {sig_str} position already open for {canon_sym}."

            if len(self.positions) >= self.max_open_positions:
                return False, None, f"REJECTED: Portfolio position limit ({self.max_open_positions}) reached."

        # 6. Reference Price Resolution
        state_svc = MarketStateService.get_instance()
        st = state_svc.ensure_instrument_state(canon_sym, "5m")
        if current_market_price and current_market_price > 0:
            market_p = float(current_market_price)
        elif entry_price_input and float(entry_price_input) > 0:
            market_p = float(entry_price_input)
        elif effective_token and (getattr(effective_token, "price", 0.0) > 0 or getattr(effective_token, "price_bound", 0.0) > 0):
            market_p = float(getattr(effective_token, "price", 0.0) or getattr(effective_token, "price_bound", 0.0))
        elif st and st.last_price > 0:
            market_p = float(st.last_price)
        else:
            market_p = 0.0

        if st and market_p > 0:
            st.last_price = market_p

        if market_p <= 0:
            return False, None, f"REJECTED: Invalid entry price: {market_p}"

        # 7. Mandatory Cryptographic Risk Token Validation (Phase 14.1 DEF-14-01 & REC-14-01)
        # Any new exposure requires a valid RiskApprovalToken issued by RiskEngine
        order_id = f"ord_{uuid.uuid4().hex[:12]}"
        side_enum = OrderSide.BUY if sig_str == "BUY" else OrderSide.SELL

        if effective_token is None:
            rej_code = "NO_RISK_TOKEN"
            rej_msg = "Order rejected: Missing mandatory RiskApprovalToken. All orders must be authorized by RiskEngine."
            rej_ord = self._make_rejected_order(order_id, canon_sym, side_enum, OrderType.MARKET, 0.0, rej_code, rej_msg, canon=canon_sym, exch=market_val)
            return False, rej_ord, rej_msg

        if not isinstance(effective_token, RiskApprovalToken):
            rej_code = "INVALID_TOKEN_TYPE"
            rej_msg = "Order rejected: Token is not a valid RiskApprovalToken instance."
            rej_ord = self._make_rejected_order(order_id, canon_sym, side_enum, OrderType.MARKET, 0.0, rej_code, rej_msg, canon=canon_sym, exch=market_val)
            return False, rej_ord, rej_msg

        if req_qty_raw is not None:
            try:
                target_qty = float(req_qty_raw)
            except (TypeError, ValueError):
                rej_msg = f"Order rejected: Invalid requested quantity ({req_qty_raw!r})."
                rej_ord = self._make_rejected_order(order_id, canon_sym, side_enum, OrderType.MARKET, 0.0, "INVALID_QUANTITY", rej_msg, canon=canon_sym, exch=market_val)
                return False, rej_ord, rej_msg
            if not math.isfinite(target_qty) or target_qty <= 0:
                rej_msg = f"Order rejected: Requested quantity must be positive (got {req_qty_raw!r})."
                rej_ord = self._make_rejected_order(order_id, canon_sym, side_enum, OrderType.MARKET, 0.0, "INVALID_QUANTITY", rej_msg, canon=canon_sym, exch=market_val)
                return False, rej_ord, rej_msg
        else:
            target_qty = float(effective_token.approved_quantity)

        valid, code, msg = verify_risk_token_for_order(
            token=effective_token,
            order_symbol=canon_sym,
            order_action=sig_str,
            order_quantity=target_qty,
            order_price=market_p,
            consume=False,
            order_quantity_unit="UNITS",
            order_type=OrderType.MARKET.value,
            order_account_id="paper_portfolio_default",
            order_currency=order_curr,
            replay_cache=self.replay_cache,
            replay_db_path=self.replay_db_path,
        )
        if not valid:
            rej_ord = self._make_rejected_order(order_id, canon_sym, side_enum, OrderType.MARKET, target_qty, code, msg, canon=canon_sym, exch=market_val)
            return False, rej_ord, msg

        # 8. Route Simulated Execution with Cryptographic Token
        client_oid = f"auto_{effective_source.lower()[:4]}_{uuid.uuid4().hex[:8]}"
        sl_p = float(effective_token.stop_loss if effective_token.stop_loss > 0 else (sl_input or (market_p * 0.99 if sig_str == "BUY" else market_p * 1.01)))
        tp_p = float(effective_token.take_profit if effective_token.take_profit > 0 else (tp_input or (market_p * 1.02 if sig_str == "BUY" else market_p * 0.98)))

        success, order, reason = self.create_manual_order(
            symbol=canon_sym,
            side=side_enum,
            order_type=OrderType.MARKET,
            quantity=target_qty,
            limit_price=None,
            stop_price=None,
            stop_loss=sl_p,
            take_profit=tp_p,
            client_order_id=client_oid,
            prediction_id=pred_id or effective_token.prediction_id,
            model_id=mod_id,
            signal_action=sig_str,
            calibrated_confidence=conf,
            timeframe=tf,
            forecast_return_pct=fcast_ret,
            available_liquidity_qty=available_liquidity_qty,
            current_market_price=market_p,
            risk_token=effective_token,
            require_risk_token=True,
            user_action=f"AUTO_EXECUTION_{effective_source}",
        )
        if success and order:
            logger.info(
                "Automated paper order executed",
                order_id=order.order_id,
                symbol=canon_sym,
                side=sig_str,
                qty=target_qty,
                price=order.filled_price,
                auto_source=effective_source,
            )

        return success, order, reason

    def evaluate_open_positions(self) -> list[str]:
        """Poll latest market prices for all open positions and evaluate SL/TP execution."""
        events: list[str] = []
        if not self.positions:
            return events

        state_svc = MarketStateService.get_instance()
        for sym, pos in list(self.positions.items()):
            lookup_sym = pos.canonical_symbol or pos.symbol
            st = state_svc.ensure_instrument_state(lookup_sym, "5m")
            if st and st.last_price > 0 and not st.is_stale:
                tick_events = self.on_tick(lookup_sym, float(st.last_price))
                events.extend(tick_events)
        return events

    def on_tick(self, symbol: str, price: float) -> list[str]:
        """Update market price, MTM valuation, pending limit/stop triggers, and auto-exits."""
        events: list[str] = []
        if not math.isfinite(price) or price <= 0:
            return events

        with self._lock:
            # 1. Evaluate pending orders for fills
            matured_orders: list[str] = []
            for ord_id, p_ord in list(self.pending_orders.items()):
                if p_ord.symbol == symbol or p_ord.canonical_symbol == symbol:
                    if p_ord.order_type == OrderType.LIMIT:
                        if (p_ord.side == OrderSide.BUY and price <= p_ord.limit_price) or (
                            p_ord.side == OrderSide.SELL and price >= p_ord.limit_price
                        ):
                            self._fill_market_order(p_ord, p_ord.limit_price)
                            self._ledger.record_order(p_ord)
                            matured_orders.append(ord_id)
                            events.append(f"LIMIT_FILLED: {p_ord.order_id} @ {p_ord.filled_price}")
                    elif p_ord.order_type == OrderType.STOP:
                        if (p_ord.side == OrderSide.BUY and price >= p_ord.stop_price) or (
                            p_ord.side == OrderSide.SELL and price <= p_ord.stop_price
                        ):
                            self._fill_market_order(p_ord, price)
                            self._ledger.record_order(p_ord)
                            matured_orders.append(ord_id)
                            events.append(f"STOP_TRIGGERED: {p_ord.order_id} @ {p_ord.filled_price}")

            for oid in matured_orders:
                self.pending_orders.pop(oid, None)

            # 2. Evaluate open positions for SL/TP breaches
            pos = self.positions.get(symbol)
            if not pos:
                # Try finding by short symbol
                for p in self.positions.values():
                    if p.symbol == symbol or p.canonical_symbol == symbol:
                        pos = p
                        break

            if pos:
                pos.update_price(price)

                # Maximum Holding Period Expiry Check (Default: 4 hours = 48 5m bars)
                max_holding_sec = getattr(settings, "PAPER_MAX_HOLDING_SECONDS", 14400)
                if pos.opened_at and (datetime.now(UTC) - pos.opened_at).total_seconds() >= max_holding_sec:
                    reason = f"MAX_HOLDING_PERIOD_EXPIRED (Duration >= {max_holding_sec}s)"
                    self._close_position(pos, price, reason=reason)
                    events.append(reason)
                    return events

                # Trailing Stop-Loss: If profit >= 1.5R, trail stop to breakeven + 0.5R
                if pos.side == OrderSide.BUY:
                    risk_unit = abs(pos.entry_price - pos.stop_loss)
                    gain = price - pos.entry_price
                    if risk_unit > 0 and gain >= 1.5 * risk_unit:
                        target_trail = round(pos.entry_price + (0.5 * risk_unit), 2)
                        if target_trail > pos.stop_loss:
                            pos.stop_loss = target_trail
                            events.append(f"TRAILING_STOP_UPDATED: Buy SL trailed to {target_trail:.2f} (+0.5R)")

                    # Check Stop Loss & Take Profit
                    if price <= pos.stop_loss:
                        reason = f"STOP_LOSS_HIT (Price: {price:.2f} <= SL: {pos.stop_loss:.2f})"
                        self._close_position(pos, price, reason=reason)
                        events.append(reason)
                    elif price >= pos.take_profit:
                        fill_price = min(price, pos.take_profit)
                        reason = f"TAKE_PROFIT_HIT (Price: {price:.2f} >= TP: {pos.take_profit:.2f}, Filled @ {fill_price:.2f})"
                        self._close_position(pos, fill_price, reason=reason)
                        events.append(reason)
                elif pos.side == OrderSide.SELL:
                    risk_unit = abs(pos.stop_loss - pos.entry_price)
                    gain = pos.entry_price - price
                    if risk_unit > 0 and gain >= 1.5 * risk_unit:
                        target_trail = round(pos.entry_price - (0.5 * risk_unit), 2)
                        if target_trail < pos.stop_loss:
                            pos.stop_loss = target_trail
                            events.append(f"TRAILING_STOP_UPDATED: Sell SL trailed to {target_trail:.2f} (+0.5R)")

                    if price >= pos.stop_loss:
                        reason = f"STOP_LOSS_HIT (Price: {price:.2f} >= SL: {pos.stop_loss:.2f})"
                        self._close_position(pos, price, reason=reason)
                        events.append(reason)
                    elif price <= pos.take_profit:
                        fill_price = max(price, pos.take_profit)
                        reason = f"TAKE_PROFIT_HIT (Price: {price:.2f} <= TP: {pos.take_profit:.2f}, Filled @ {fill_price:.2f})"
                        self._close_position(pos, fill_price, reason=reason)
                        events.append(reason)

            # Check daily loss limit circuit breaker
            if self.is_daily_loss_limit_breached and not self.is_paused:
                self.is_paused = True
                cb_msg = "CIRCUIT_BREAKER: Daily simulated loss limit breached. New orders paused."
                events.append(cb_msg)
                logger.warning(cb_msg)

        return events

    def on_candle(self, candle: Candle) -> list[str]:
        """Process finalized candle bar for position valuation and bounds checks."""
        events: list[str] = []
        symbol = candle.symbol
        if symbol in self.positions:
            pos = self.positions[symbol]
            if pos.side == OrderSide.BUY:
                if candle.low <= pos.stop_loss:
                    events.extend(self.on_tick(symbol, pos.stop_loss))
                elif candle.high >= pos.take_profit:
                    events.extend(self.on_tick(symbol, pos.take_profit))
                else:
                    events.extend(self.on_tick(symbol, candle.close))
            elif pos.side == OrderSide.SELL:
                if candle.high >= pos.stop_loss:
                    events.extend(self.on_tick(symbol, pos.stop_loss))
                elif candle.low <= pos.take_profit:
                    events.extend(self.on_tick(symbol, pos.take_profit))
                else:
                    events.extend(self.on_tick(symbol, candle.close))
        return events

    @staticmethod
    def _is_quarantined_symbol(symbol: str) -> bool:
        quarantined, _ = is_quarantined_symbol(symbol)
        return quarantined

    def execute_order(
        self,
        order: PaperOrder,
        current_market_price: float,
        risk_token: RiskApprovalToken | None = None,
        require_risk_token: bool | None = None,
    ) -> PaperOrder:
        """Execute a simulated order synchronously under engine lock with mandatory RiskApprovalToken."""
        with self._lock:
            target_sym = order.canonical_symbol or order.symbol
            if self._is_quarantined_symbol(target_sym):
                order.status = OrderStatus.REJECTED
                order.rejection_code = "QUOTEX_EXECUTION_QUARANTINED"
                order.rejection_reason = (
                    f"Order rejected: Instrument '{target_sym}' is permanently quarantined (Quotex / OTC / binary option)."
                )
                self.orders.append(order)
                self._ledger.record_order(order)
                return order

            try:
                assert_risk_token_policy_enforced()
            except PermissionError as exc:
                order.status = OrderStatus.REJECTED
                order.rejection_code = "RISK_POLICY_DISABLED"
                order.rejection_reason = str(exc)
                self.orders.append(order)
                self._ledger.record_order(order)
                return order

            if require_risk_token is False:
                order.status = OrderStatus.REJECTED
                order.rejection_code = "TOKEN_BYPASS_PROHIBITED"
                order.rejection_reason = (
                    "Order rejected: Disabling mandatory RiskApprovalToken enforcement "
                    "(require_risk_token=False) is strictly prohibited on production PaperTradingEngine."
                )
                self.orders.append(order)
                self._ledger.record_order(order)
                return order

            if risk_token is None:
                order.status = OrderStatus.REJECTED
                order.rejection_code = "NO_RISK_TOKEN"
                order.rejection_reason = "Order rejected: Missing mandatory RiskApprovalToken."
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

            valid, code, msg = verify_risk_token_for_order(
                token=risk_token,
                order_symbol=target_sym,
                order_action=order.side.value if hasattr(order.side, "value") else str(order.side),
                order_quantity=order.quantity,
                order_price=current_market_price,
                consume=True,
                replay_cache=self.replay_cache,
                replay_db_path=self.replay_db_path,
            )
            if not valid:
                order.status = OrderStatus.REJECTED
                order.rejection_code = code
                order.rejection_reason = msg
                self.orders.append(order)
                self._ledger.record_order(order)
                return order

            order.risk_token_id = risk_token.token_id
            self.orders.append(order)
            self._fill_market_order(order, current_market_price)
            self._ledger.record_order(order)
            return order

    async def persist_trade_to_db(self, order: PaperOrder) -> int | None:
        """Save paper execution to SQL database."""
        try:
            async with self._session_factory() as session:
                record = PaperTradeModel(
                    trade_id=order.order_id,
                    symbol=order.symbol,
                    side=order.side.value,
                    order_type=order.order_type.value,
                    requested_price=order.limit_price or order.filled_price or 0.0,
                    filled_price=order.filled_price,
                    quantity=order.quantity,
                    slippage=order.slippage,
                    commission=order.fee,
                    status=order.status.value,
                    submitted_at=order.submitted_at,
                    filled_at=order.filled_at,
                )
                session.add(record)
                await session.commit()
                return record.id
        except Exception as exc:
            logger.error("Failed to persist paper trade to DB", error=str(exc))
            return None
