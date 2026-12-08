"""Trading Intelligence Platform - Pre-Trade Risk Engine & Portfolio Gatekeeper.

Enforces firm-wide exposure caps, drawdown circuit breakers, position limits,
independent risk geometry verification, transaction cost friction checks,
and mathematical sizing before any order can be routed to execution.
"""

from __future__ import annotations

import math
import threading
import uuid
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from core.database import get_db_session
from core.logging import get_logger
from core.symbol_resolver import SymbolResolver
from core.tokens import RiskApprovalToken
from data.storage.models import RiskEventModel
from models.base import SignalAction
from risk.limits import RiskLimits
from risk.sizing import PositionSizer
from signals.fusion import FinalSignalDecision

logger = get_logger(__name__)


SECTOR_MAP: dict[str, str] = {
    "TCS": "TECHNOLOGY",
    "INFY": "TECHNOLOGY",
    "WIPRO": "TECHNOLOGY",
    "HCLTECH": "TECHNOLOGY",
    "TECHM": "TECHNOLOGY",
    "HDFCBANK": "BANKING",
    "ICICIBANK": "BANKING",
    "SBIN": "BANKING",
    "KOTAKBANK": "BANKING",
    "AXISBANK": "BANKING",
    "RELIANCE": "ENERGY",
    "ONGC": "ENERGY",
    "BPCL": "ENERGY",
    "IOC": "ENERGY",
    "TATASTEEL": "METALS",
    "JSWSTEEL": "METALS",
    "HINDALCO": "METALS",
    "EURUSD": "FOREX",
    "EURCHF": "FOREX",
    "GBPUSD": "FOREX",
    "USDJPY": "FOREX",
    "BTC": "CRYPTO",
    "ETH": "CRYPTO",
}


def get_symbol_sector(symbol: str) -> str:
    """Resolve industry sector for portfolio concentration checks."""
    clean = symbol.split(":")[-1].upper().replace("-", "").replace("/", "").replace("USD", "")
    for k, v in SECTOR_MAP.items():
        if k in clean:
            return v
    return "DIVERSIFIED"


class RiskDecisionStatus(str, Enum):
    APPROVED = "APPROVED"
    RESIZED = "RESIZED"
    REJECTED = "REJECTED"


class RiskDecision(BaseModel):
    """Immutable audit outcome of the pre-trade risk evaluation."""

    status: RiskDecisionStatus
    symbol: str
    action: SignalAction
    requested_quantity: float
    approved_quantity: float
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward_ratio: float
    rejection_reason: str | None = None
    rejection_code: str | None = None
    approval_token: RiskApprovalToken | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RiskEngine:
    """Stateful portfolio risk coordinator and pre-trade gatekeeper.

    Enforces non-negotiable risk constraints:
    1. Rejects invalid numeric values (NaN, Inf, <= 0).
    2. Enforces independent directional validity of stop-loss and take-profit.
    3. Recalculates risk/reward rather than trusting caller-supplied values.
    4. Enforces peak-to-trough and daily drawdown circuit breakers.
    5. Validates portfolio exposure, single-asset concentration, and gross leverage.
    6. Disallows uneconomic trades where transaction frictions eliminate target profits.
    7. Operates purely as a research gatekeeper; never places orders or simulates fills.
    """

    _instance: RiskEngine | None = None
    _singleton_lock = threading.Lock()

    @classmethod
    def get_instance(cls, initial_capital: float = 100000.0, limits: RiskLimits | None = None) -> RiskEngine:
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls(initial_capital=initial_capital, limits=limits)
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._singleton_lock:
            cls._instance = None

    def __init__(
        self,
        initial_capital: float = 100000.0,
        limits: RiskLimits | None = None,
        session_factory: Any | None = None,
    ) -> None:
        self.limits = limits or RiskLimits()
        self._session_factory = session_factory or get_db_session

        self.equity: float = float(initial_capital)
        self.peak_equity: float = float(initial_capital)
        self.session_start_equity: float = float(initial_capital)
        self.open_positions: dict[str, float] = {}  # symbol -> notional exposure

        # Consecutive loss tracking & circuit breakers
        self.consecutive_losses: int = 0
        self.cooldown_until: datetime | None = None
        self.session_lockout: bool = False

    def record_trade_outcome(self, pnl: float, timestamp: datetime | None = None) -> None:
        """Update consecutive loss counter and trigger cooldown or lockout when breached."""
        if pnl < 0:
            self.consecutive_losses += 1
            if self.consecutive_losses >= self.limits.max_consecutive_losses_lockout:
                self.session_lockout = True
                logger.critical(
                    "Risk Engine: Session lockout triggered by consecutive losses",
                    consecutive_losses=self.consecutive_losses,
                    threshold=self.limits.max_consecutive_losses_lockout,
                )
            elif self.consecutive_losses >= self.limits.max_consecutive_losses_cooldown:
                now_utc = timestamp or datetime.now(UTC)
                self.cooldown_until = now_utc + timedelta(minutes=self.limits.cooldown_duration_minutes)
                logger.warning(
                    "Risk Engine: Trading cooldown triggered by consecutive losses",
                    consecutive_losses=self.consecutive_losses,
                    cooldown_until=self.cooldown_until.isoformat(),
                )
        elif pnl > 0:
            self.consecutive_losses = 0

    def update_portfolio_state(self, current_equity: float, open_positions: dict[str, float]) -> None:
        """Update live equity and position tracking with numeric validation."""
        if not math.isfinite(current_equity) or current_equity <= 0:
            logger.warning("Attempted to update portfolio with invalid equity", equity=current_equity)
            return

        clean_positions: dict[str, float] = {}
        for sym, notional in (open_positions or {}).items():
            if math.isfinite(notional) and notional >= 0:
                clean_positions[sym] = float(notional)
            else:
                logger.warning("Sanitizing invalid position notional", symbol=sym, notional=notional)

        self.equity = current_equity
        if current_equity > self.peak_equity:
            self.peak_equity = current_equity
        self.open_positions = clean_positions

    def reset_daily_session(self) -> None:
        """Reset starting equity and intraday consecutive loss lockout at start of new day."""
        self.session_start_equity = self.equity
        self.session_lockout = False
        self.consecutive_losses = 0
        self.cooldown_until = None

    @staticmethod
    def _is_quotex_or_quarantined_symbol(symbol: str) -> tuple[bool, str]:
        """Fail-closed check blocking all Quotex, binary option, OTC, or proxy symbols."""
        from core.tokens import is_quarantined_symbol

        return is_quarantined_symbol(symbol)

    @staticmethod
    def _fx_usd_metrics(symbol: str, price: float, stop_loss: float) -> tuple[float, float]:
        """Return `(usd_notional_per_unit, usd_sl_risk_per_unit)` under BASE_CURRENCY_UNITS contract."""
        from forex.registry import ForexRegistry
        from forex.risk.pip_calculator import DEFAULT_FX_RATES

        spec = ForexRegistry.get(symbol)
        sl_dist = abs(float(price) - float(stop_loss))
        if spec is None or price <= 0:
            return float(price), sl_dist

        base = spec.base_currency.upper()
        quote = spec.quote_currency.upper()
        if quote == "USD":
            quote_to_usd = 1.0
        elif base == "USD":
            quote_to_usd = 1.0 / float(price)
        elif quote in DEFAULT_FX_RATES and DEFAULT_FX_RATES[quote] > 0:
            quote_to_usd = float(DEFAULT_FX_RATES[quote])
        else:
            quote_to_usd = 1.0

        usd_per_unit = 1.0 if base == "USD" else float(price) * quote_to_usd
        usd_risk_per_unit = sl_dist * quote_to_usd
        return usd_per_unit, usd_risk_per_unit

    def evaluate_trade(
        self,
        signal: FinalSignalDecision,
        requested_quantity: float | None = None,
        order_type: str = "ANY",
        account_id: str | None = None,
        currency: str | None = None,
    ) -> RiskDecision:
        """Evaluate trade setup against all risk constraints and determine safe quantity."""
        symbol = signal.symbol
        price = signal.entry_price
        action = signal.action
        req_q = float(requested_quantity) if (requested_quantity and requested_quantity > 0) else 0.0

        quarantined, q_reason = self._is_quotex_or_quarantined_symbol(symbol)
        if quarantined:
            return self._create_rejection(
                signal=signal,
                requested_quantity=req_q,
                reason=(
                    f"QUOTEX_EXECUTION_QUARANTINED: {q_reason} Quotex and synthetic OTC "
                    "instruments are data-import only; RiskApprovalToken issuance is prohibited."
                ),
                rejection_code="QUOTEX_EXECUTION_QUARANTINED",
            )

        # 0. Portfolio State Consistency Guard
        if not math.isfinite(self.equity) or self.equity <= 0:
            return self._create_rejection(
                signal,
                req_q,
                "Inconsistent portfolio state: Portfolio equity must be a positive, finite number",
                rejection_code="INCONSISTENT_PORTFOLIO_STATE",
            )

        if not isinstance(self.open_positions, dict) or any(
            not math.isfinite(n) or n < 0 for n in self.open_positions.values()
        ):
            return self._create_rejection(
                signal,
                req_q,
                "Inconsistent portfolio state: Corrupted or negative position notionals detected",
                rejection_code="INCONSISTENT_PORTFOLIO_STATE",
            )

        # Check consecutive loss lockout
        if self.session_lockout:
            return self._create_rejection(
                signal,
                req_q,
                f"Session lockout active: {self.consecutive_losses} consecutive losses reached limit ({self.limits.max_consecutive_losses_lockout})",
                rejection_code="CONSECUTIVE_LOSS_LOCKOUT",
            )

        # Check consecutive loss cooldown
        now_utc = datetime.now(UTC)
        if self.cooldown_until and now_utc < self.cooldown_until:
            remaining_mins = max(1, int((self.cooldown_until - now_utc).total_seconds() / 60))
            return self._create_rejection(
                signal,
                req_q,
                f"Trading cooldown active: {remaining_mins} minutes remaining after {self.consecutive_losses} consecutive losses",
                rejection_code="CONSECUTIVE_LOSS_COOLDOWN",
            )

        # 1. Action Validation (Reject NO_TRADE signals immediately)
        if action == SignalAction.NO_TRADE:
            return RiskDecision(
                status=RiskDecisionStatus.REJECTED,
                symbol=symbol,
                action=action,
                requested_quantity=0.0,
                approved_quantity=0.0,
                entry_price=price,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
                risk_reward_ratio=signal.risk_reward_ratio,
                rejection_reason="Signal action is NO_TRADE",
                rejection_code="NO_TRADE_SIGNAL",
            )

        if action not in (SignalAction.BUY, SignalAction.SELL):
            return self._create_rejection(
                signal,
                req_q,
                f"Unsupported signal action: {action}",
                rejection_code="INVALID_ACTION",
            )

        # 2. Confidence & Uncertainty Validation
        conf = signal.confidence
        if not math.isfinite(conf) or conf <= 0.0 or conf > 1.0:
            return self._create_rejection(
                signal,
                req_q,
                f"Invalid confidence score ({conf}): must be finite number in (0.0, 1.0]",
                rejection_code="INVALID_CONFIDENCE",
            )

        evidence = signal.evidence or {}
        if evidence.get("uncertainty_abstention") is True or evidence.get("is_contradictory") is True:
            return self._create_rejection(
                signal,
                req_q,
                "Signal flagged with high directional uncertainty or contradictory evidence",
                rejection_code="UNCERTAIN_SIGNAL",
            )

        # 3. Explicit Data-Quality Rejection Conditions
        status_code = getattr(signal, "status", "EVALUATED")
        if status_code in (
            "INVALID_MARKET_INPUT",
            "DATA_QUALITY_FAILURE",
            "STALE_DATA",
            "PRODUCER_DISCONNECTED",
            "QUOTEX_LIVE_DATA_UNAVAILABLE",
            "LIQUIDITY_VACUUM",
        ):
            return self._create_rejection(
                signal,
                req_q,
                f"Data quality rejection: signal status is {status_code}",
                rejection_code="DATA_QUALITY_REJECTION",
            )

        # Excessive spread or liquidity vacuum check
        spread_bps = float(evidence.get("spread_bps", 5.0))
        if spread_bps >= 35.0 or evidence.get("microstructure", {}).get("liquidity_vacuum") == 1:
            return self._create_rejection(
                signal,
                req_q,
                f"Execution blocked: market spread ({spread_bps:.1f} bps) exceeds limit (35 bps) or liquidity vacuum is active",
                rejection_code="DATA_QUALITY_EXCESSIVE_SPREAD",
            )

        # 4. Numeric Sanity for Price, Stop-Loss, and Take-Profit
        sl = signal.stop_loss
        tp = signal.take_profit
        if (
            not math.isfinite(price) or price <= 0.0 or
            not math.isfinite(sl) or sl <= 0.0 or
            not math.isfinite(tp) or tp <= 0.0
        ):
            return self._create_rejection(
                signal,
                req_q,
                f"Invalid entry price ({price}), stop loss ({sl}), or take profit ({tp}): must be positive, finite numbers",
                rejection_code="INVALID_NUMERIC_DATA",
            )

        # 5. Independent Directional Risk Geometry Validation
        if action == SignalAction.BUY:
            if sl >= price:
                return self._create_rejection(
                    signal,
                    req_q,
                    f"Invalid BUY risk geometry: stop loss ({sl}) must be strictly below entry price ({price})",
                    rejection_code="INVALID_RISK_GEOMETRY",
                )
            if tp <= price:
                return self._create_rejection(
                    signal,
                    req_q,
                    f"Invalid BUY risk geometry: take profit ({tp}) must be strictly above entry price ({price})",
                    rejection_code="INVALID_RISK_GEOMETRY",
                )
        elif action == SignalAction.SELL:
            if sl <= price:
                return self._create_rejection(
                    signal,
                    req_q,
                    f"Invalid SELL risk geometry: stop loss ({sl}) must be strictly above entry price ({price})",
                    rejection_code="INVALID_RISK_GEOMETRY",
                )
            if tp >= price:
                return self._create_rejection(
                    signal,
                    req_q,
                    f"Invalid SELL risk geometry: take profit ({tp}) must be strictly below entry price ({price})",
                    rejection_code="INVALID_RISK_GEOMETRY",
                )

        # 6. Recalculate Risk/Reward Rather than Trusting Caller-Supplied Values
        sl_dist = abs(price - sl)
        tp_dist = abs(tp - price)

        if sl_dist <= 1e-8:
            return self._create_rejection(
                signal,
                req_q,
                "Stop loss distance is zero or negligible",
                rejection_code="INVALID_RISK_GEOMETRY",
            )

        recalculated_rr = round(tp_dist / sl_dist, 4)
        if recalculated_rr < self.limits.min_risk_reward_ratio:
            return self._create_rejection(
                signal,
                req_q,
                f"Risk/Reward {recalculated_rr:.2f} below minimum requirement {self.limits.min_risk_reward_ratio:.2f}",
                rejection_code="INSUFFICIENT_RISK_REWARD",
                recalculated_rr=recalculated_rr,
            )

        # 7. Realistic Transaction Cost & Slippage Frictions
        fee_rate = 0.0003      # 3 bps brokerage/exchange fee per leg
        slippage_rate = 0.0005  # 5 bps estimated slippage per leg
        friction_rate = 2.0 * (fee_rate + slippage_rate)  # 16 bps roundtrip
        friction_cost_per_unit = price * friction_rate
        net_reward_per_unit = tp_dist - friction_cost_per_unit

        if net_reward_per_unit <= 0.0 or friction_cost_per_unit >= (0.50 * tp_dist):
            return self._create_rejection(
                signal,
                req_q,
                f"Uneconomic trade: expected transaction friction ({friction_cost_per_unit:.4f}) eliminates or exceeds 50% of target reward ({tp_dist:.4f})",
                rejection_code="UNECONOMIC_AFTER_TRANSACTION_COSTS",
                recalculated_rr=recalculated_rr,
            )

        # 8. Peak-to-Trough Drawdown Circuit Breaker
        current_dd = (self.peak_equity - self.equity) / self.peak_equity if self.peak_equity > 0 else 0.0
        if current_dd >= self.limits.max_drawdown_limit_pct:
            reason = f"Max drawdown circuit breaker triggered! Drawdown {current_dd*100:.1f}% >= limit {self.limits.max_drawdown_limit_pct*100:.1f}%"
            logger.critical("Trade rejected by Risk Engine: Max Drawdown Breaker", reason=reason)
            return self._create_rejection(
                signal,
                req_q,
                reason,
                rejection_code="CIRCUIT_BREAKER_MAX_DRAWDOWN",
                recalculated_rr=recalculated_rr,
            )

        # 9. Daily Drawdown Circuit Breaker
        daily_dd = (self.session_start_equity - self.equity) / self.session_start_equity if self.session_start_equity > 0 else 0.0
        if daily_dd >= self.limits.daily_drawdown_limit_pct:
            reason = f"Daily loss limit breached! Daily drop {daily_dd*100:.1f}% >= limit {self.limits.daily_drawdown_limit_pct*100:.1f}%"
            logger.warning("Trade rejected by Risk Engine: Daily Loss Limit", reason=reason)
            return self._create_rejection(
                signal,
                req_q,
                reason,
                rejection_code="CIRCUIT_BREAKER_DAILY_LOSS",
                recalculated_rr=recalculated_rr,
            )

        # 10. Maximum Open Positions Limit
        if symbol not in self.open_positions and len(self.open_positions) >= self.limits.max_open_positions:
            reason = f"Max concurrent positions reached ({len(self.open_positions)}/{self.limits.max_open_positions})"
            return self._create_rejection(
                signal,
                req_q,
                reason,
                rejection_code="EXPOSURE_LIMIT_MAX_POSITIONS",
                recalculated_rr=recalculated_rr,
            )

        # 11. Mathematical Position Sizing (Research output envelope)
        safe_quantity = PositionSizer.calculate_fixed_fractional_size(
            equity=self.equity,
            entry_price=price,
            stop_loss=sl,
            risk_per_trade_pct=self.limits.max_risk_per_trade_pct,
            max_position_pct=self.limits.max_single_position_pct,
        )

        if safe_quantity <= 0.0:
            reason = "Calculated position size is zero or invalid price/stop-loss distance"
            return self._create_rejection(
                signal,
                req_q,
                reason,
                rejection_code="INVALID_POSITION_SIZE",
                recalculated_rr=recalculated_rr,
            )

        # 12. Single-Asset Concentration & Sizing Enforcement
        inst = SymbolResolver.resolve(symbol)
        status = RiskDecisionStatus.APPROVED
        effective_req_q = req_q if req_q > 0 else safe_quantity
        final_quantity = effective_req_q

        if requested_quantity is not None and requested_quantity > safe_quantity:
            status = RiskDecisionStatus.RESIZED
            final_quantity = safe_quantity
            logger.info("Resized trade quantity to fit risk limits", original=req_q, approved=safe_quantity)
        elif requested_quantity is None:
            final_quantity = safe_quantity
            effective_req_q = safe_quantity

        # Enforce maximum single-position concentration limit when existing position is open
        current_symbol_notional = self.open_positions.get(symbol, 0.0)
        if current_symbol_notional > 0:
            max_alloc_dollars = max(0.0, (self.equity * self.limits.max_single_position_pct) - current_symbol_notional)
            allowed_concentration_q = max_alloc_dollars / price if price > 0 else 0.0

            if final_quantity > allowed_concentration_q:
                if requested_quantity is not None and allowed_concentration_q <= 0:
                    concentration_pct = (current_symbol_notional + (final_quantity * price)) / self.equity
                    reason = f"Single position concentration {concentration_pct*100:.1f}% exceeds max limit {self.limits.max_single_position_pct*100:.1f}%"
                    return self._create_rejection(
                        signal,
                        effective_req_q,
                        reason,
                        rejection_code="EXPOSURE_LIMIT_CONCENTRATION",
                        recalculated_rr=recalculated_rr,
                    )
                else:
                    final_quantity = allowed_concentration_q
                    status = RiskDecisionStatus.RESIZED

        # Enforce sector concentration limit across all open positions in the same sector
        sector = get_symbol_sector(symbol)
        current_sector_notional = sum(
            notional for sym, notional in self.open_positions.items()
            if get_symbol_sector(sym) == sector
        )
        max_sector_dollars = max(0.0, (self.equity * self.limits.max_sector_exposure_pct) - current_sector_notional)
        allowed_sector_q = max_sector_dollars / price if price > 0 else 0.0

        if final_quantity > allowed_sector_q:
            if requested_quantity is not None and allowed_sector_q <= 0:
                concentration_pct = (current_sector_notional + (final_quantity * price)) / self.equity
                reason = f"Sector '{sector}' concentration {concentration_pct*100:.1f}% exceeds max limit {self.limits.max_sector_exposure_pct*100:.1f}%"
                return self._create_rejection(
                    signal,
                    effective_req_q,
                    reason,
                    rejection_code="EXPOSURE_LIMIT_SECTOR",
                    recalculated_rr=recalculated_rr,
                )
            else:
                final_quantity = min(final_quantity, allowed_sector_q)
                status = RiskDecisionStatus.RESIZED

        # Apply instrument tick & lot size constraints if instrument is registered
        if inst:
            final_quantity = inst.round_quantity(final_quantity)
            if requested_quantity is None:
                effective_req_q = final_quantity
            if final_quantity <= 0:
                reason = f"Quantity {final_quantity} below minimum lot size ({inst.lot_size})"
                return self._create_rejection(
                    signal,
                    effective_req_q,
                    reason,
                    rejection_code="INSTRUMENT_BELOW_MIN_LOT",
                    recalculated_rr=recalculated_rr,
                )

        # 13. Total Portfolio Gross Leverage Check
        current_exposure = sum(self.open_positions.values())
        new_trade_notional = final_quantity * price
        total_projected_exposure = current_exposure + new_trade_notional
        projected_leverage = total_projected_exposure / self.equity if self.equity > 0 else 99.0

        if projected_leverage > self.limits.max_portfolio_leverage:
            reason = f"Portfolio leverage {projected_leverage:.2f}x exceeds max limit {self.limits.max_portfolio_leverage:.2f}x"
            return self._create_rejection(
                signal,
                effective_req_q,
                reason,
                rejection_code="EXPOSURE_LIMIT_LEVERAGE",
                recalculated_rr=recalculated_rr,
            )

        # 13b. Canonical Policy, FX USD-Equivalent Sizing & Unit Contract Enforcement
        from core.instrument import MarketType as _MarketType
        from core.tokens import assert_risk_token_policy_enforced, canonicalize_token_symbol

        try:
            assert_risk_token_policy_enforced()
        except PermissionError as exc:
            return self._create_rejection(
                signal=signal,
                requested_quantity=req_q,
                reason=str(exc),
                rejection_code="RISK_POLICY_DISABLED",
            )

        if inst is not None and inst.market == _MarketType.FOREX:
            usd_per_unit, usd_risk_per_unit = self._fx_usd_metrics(inst.canonical_symbol, price, sl)
            eq_val = max(float(getattr(self, "equity", 0.0) or 0.0), 0.0)
            max_single_usd = eq_val * float(getattr(self.limits, "max_single_position_pct", 0.25))
            max_risk_usd = eq_val * float(getattr(self.limits, "max_risk_per_trade_pct", 0.015))
            step_units = float(inst.lot_size or 1000.0)

            max_units_by_conc = (max_single_usd / usd_per_unit) if usd_per_unit > 0 else final_quantity
            max_units_by_risk = (max_risk_usd / usd_risk_per_unit) if usd_risk_per_unit > 0 else final_quantity
            safe_units_cap = min(max_units_by_conc, max_units_by_risk)

            if requested_quantity is not None and req_q > 0:
                if req_q * usd_per_unit > max_single_usd * 1.0001:
                    return self._create_rejection(
                        signal=signal,
                        requested_quantity=req_q,
                        reason=(
                            f"FX single-asset USD exposure {req_q * usd_per_unit:.2f} exceeds "
                            f"limit {max_single_usd:.2f} ({symbol})."
                        ),
                        rejection_code="EXPOSURE_LIMIT_SINGLE_ASSET",
                    )
            elif final_quantity > safe_units_cap:
                floored = float(int(safe_units_cap // step_units) * step_units)
                if floored < step_units:
                    return self._create_rejection(
                        signal=signal,
                        requested_quantity=req_q,
                        reason=f"Calculated FX USD-normalized size below minimum unit step ({step_units}) for {symbol}.",
                        rejection_code="POSITION_SIZE_ZERO",
                    )
                final_quantity = floored

        canon_tok_sym, canon_mkt = canonicalize_token_symbol(symbol)
        token_symbol = (
            inst.canonical_symbol
            if inst is not None
            else (canon_tok_sym if not canon_tok_sym.startswith("UNRESOLVED:") else str(symbol).strip().upper())
        )
        px_decimals = 6 if price < 10.0 else 4
        is_fx = (inst is not None and inst.market == _MarketType.FOREX) or canon_mkt == "FOREX"
        tok_qty_unit = "BASE_CURRENCY_UNITS" if is_fx else "UNITS"
        tok_order_type = str(order_type or getattr(signal, "order_type", "ANY") or "ANY").upper().strip()
        tok_account_id = str(
            account_id
            or getattr(signal, "account_id", "")
            or ("forex_sim_primary" if is_fx else "paper_portfolio_default")
        ).strip()
        if currency:
            tok_currency = str(currency).upper().strip()
        elif is_fx:
            tok_currency = "USD"
        elif inst is not None and getattr(inst, "quote_currency", None):
            tok_currency = str(inst.quote_currency).upper().strip()
        else:
            from paper_trading.currency import resolve_instrument_currency
            tok_currency = resolve_instrument_currency(token_symbol, canon_mkt)

        # 14. Issue Cryptographic RiskApprovalToken for Approved / Resized Trade
        token = RiskApprovalToken(
            prediction_id=getattr(signal, "prediction_id", "") or "",
            symbol=token_symbol,
            action="BUY" if action == SignalAction.BUY else "SELL",
            approved_quantity=final_quantity,
            price_bound=round(price * 1.005, px_decimals) if action == SignalAction.BUY else round(price * 0.995, px_decimals),
            stop_loss=sl,
            take_profit=tp,
            quantity_unit=tok_qty_unit,
            order_type=tok_order_type,
            account_id=tok_account_id,
            currency=tok_currency,
            risk_limits_version=str(getattr(self.limits, "version", "1.0")),
        ).sign()

        # 15. Approved or Resized Risk Decision
        decision = RiskDecision(
            status=status,
            symbol=symbol,
            action=action,
            requested_quantity=effective_req_q,
            approved_quantity=final_quantity,
            entry_price=price,
            stop_loss=sl,
            take_profit=tp,
            risk_reward_ratio=recalculated_rr,
            approval_token=token,
            details={
                "equity": self.equity,
                "drawdown_pct": round(current_dd, 4),
                "daily_drawdown_pct": round(daily_dd, 4),
                "leverage": round(projected_leverage, 2),
                "notional_exposure": round(new_trade_notional, 2),
                "single_asset_concentration_pct": round((current_symbol_notional + new_trade_notional) / self.equity, 4),
                "friction_cost_per_unit": round(friction_cost_per_unit, 4),
                "net_reward_per_unit": round(net_reward_per_unit, 4),
                "is_research_output": True,
            },
        )
        return decision

    def issue_manual_approval_token(
        self,
        symbol: str,
        action: str,
        quantity: float,
        price: float,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        prediction_id: str = "",
        order_type: str = "ANY",
        account_id: str | None = None,
        currency: str | None = None,
    ) -> tuple[bool, RiskApprovalToken | None, str]:
        """Pre-evaluate and issue a cryptographic RiskApprovalToken for a manual trade request."""
        act_enum = SignalAction.BUY if action.upper() in ("BUY", "ORDERSIDE.BUY") else SignalAction.SELL
        sl = stop_loss if (stop_loss is not None and stop_loss > 0) else (price * 0.99 if act_enum == SignalAction.BUY else price * 1.01)
        tp = take_profit if (take_profit is not None and take_profit > 0) else (price * 1.025 if act_enum == SignalAction.BUY else price * 0.975)
        rr = abs(tp - price) / abs(price - sl) if abs(price - sl) > 0 else 0.0

        signal = FinalSignalDecision(
            signal_id=f"sig_man_{uuid.uuid4().hex[:8]}",
            symbol=symbol,
            action=act_enum,
            confidence=0.85,
            calibrated_confidence=0.85,
            entry_price=price,
            stop_loss=sl,
            take_profit=tp,
            risk_reward_ratio=rr,
            timeframe="5m",
            model_id="MANUAL_REQUEST",
            timestamp=datetime.now(UTC),
            prediction_id=prediction_id or f"pred_man_{uuid.uuid4().hex[:8]}",
        )
        decision = self.evaluate_trade(
            signal,
            requested_quantity=quantity,
            order_type=order_type,
            account_id=account_id,
            currency=currency,
        )
        if decision.status in (RiskDecisionStatus.APPROVED, RiskDecisionStatus.RESIZED) and decision.approval_token:
            return True, decision.approval_token, "Approved"
        return False, None, decision.rejection_reason or "Risk evaluation rejected"

    def _create_rejection(
        self,
        signal: FinalSignalDecision,
        requested_quantity: float,
        reason: str,
        rejection_code: str | None = None,
        recalculated_rr: float | None = None,
    ) -> RiskDecision:
        rr = recalculated_rr if recalculated_rr is not None else signal.risk_reward_ratio
        return RiskDecision(
            status=RiskDecisionStatus.REJECTED,
            symbol=signal.symbol,
            action=signal.action,
            requested_quantity=requested_quantity,
            approved_quantity=0.0,
            entry_price=signal.entry_price,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            risk_reward_ratio=rr,
            rejection_reason=reason,
            rejection_code=rejection_code,
            details={
                "equity": self.equity,
                "rejection_code": rejection_code,
                "is_research_output": True,
            },
        )

    async def log_risk_event(self, decision: RiskDecision) -> None:
        """Persist risk decision in SQL audit ledger."""
        try:
            async with self._session_factory() as session:
                event = RiskEventModel(
                    event_id=f"risk_{int(datetime.now(UTC).timestamp()*1000)}",
                    symbol=decision.symbol,
                    risk_check=decision.status.value,
                    decision=decision.status.value,
                    requested_exposure=decision.requested_quantity * decision.entry_price,
                    limit_value=self.equity * self.limits.max_single_position_pct,
                    details={
                        "rejection_reason": decision.rejection_reason,
                        "rejection_code": decision.rejection_code,
                        "approved_quantity": decision.approved_quantity,
                        "stop_loss": decision.stop_loss,
                        "take_profit": decision.take_profit,
                        **decision.details,
                    },
                )
                session.add(event)
                await session.commit()
        except Exception as exc:
            logger.error("Failed to log risk event to database", error=str(exc))
