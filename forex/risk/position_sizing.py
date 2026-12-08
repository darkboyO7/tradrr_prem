"""Forex Position Sizing and Multi-Currency Risk Enforcement.

Implements:
1. Volatility-budgeted lot sizing based on account equity and pip risk.
2. Standard lot (100k), mini lot (10k), and micro lot (1k) lot step quantization.
3. Margin requirement calculations respecting ESMA/FCA leverage caps.
4. Independent multi-currency risk budget validation (USD, INR, EUR, GBP, JPY).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from forex.registry import ForexRegistry
from forex.risk.pip_calculator import DEFAULT_FX_RATES, ForexPipCalculator


@dataclass(frozen=True)
class ForexPositionSizingResult:
    """Calculated position sizing and margin plan."""

    symbol: str
    lots: float
    units: float
    stop_loss_pips: float
    pip_value_per_lot: float
    risk_budget: float
    actual_risk_amount: float
    margin_required: float
    notional_value: float
    leverage_used: int
    account_currency: str
    is_valid: bool
    rejection_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "lots": self.lots,
            "units": self.units,
            "stop_loss_pips": self.stop_loss_pips,
            "pip_value_per_lot": self.pip_value_per_lot,
            "risk_budget": self.risk_budget,
            "actual_risk_amount": self.actual_risk_amount,
            "margin_required": self.margin_required,
            "notional_value": self.notional_value,
            "leverage_used": self.leverage_used,
            "account_currency": self.account_currency,
            "is_valid": self.is_valid,
            "rejection_reason": self.rejection_reason,
        }


class ForexPositionSizer:
    """Calculates risk-controlled lot sizing and margin constraints."""

    @classmethod
    def calculate_order_sizing(
        cls,
        symbol: str,
        entry_price: float,
        stop_loss_price: float,
        account_equity: float,
        free_margin: float,
        risk_pct: float = 0.01,         # 1% equity risk default
        max_risk_amount: float = 1000.0, # Cap in account currency
        account_currency: str = "USD",
        leverage: int | None = None,
    ) -> ForexPositionSizingResult:
        spec = ForexRegistry.get(symbol)
        if not spec:
            return cls._make_invalid(symbol, "Unknown Forex symbol", account_currency)

        if entry_price <= 0.0 or stop_loss_price <= 0.0:
            return cls._make_invalid(symbol, "Invalid entry or stop loss price", account_currency)

        sl_distance = abs(entry_price - stop_loss_price)
        sl_pips = spec.calculate_pips(sl_distance)
        min_sl_pips = 5.0  # Minimum 5 pips to avoid spread friction stopouts
        if sl_pips < min_sl_pips:
            sl_pips = min_sl_pips

        lev = leverage or spec.max_leverage
        risk_budget = min(account_equity * risk_pct, max_risk_amount)

        # Pip value for 1.0 standard lot in account currency
        pip_val_1_lot = ForexPipCalculator.calculate_pip_value(
            symbol=symbol,
            lots=1.0,
            current_price=entry_price,
            account_currency=account_currency,
        )

        if pip_val_1_lot <= 0.0 or sl_pips <= 0.0:
            return cls._make_invalid(symbol, "Invalid pip value or SL distance", account_currency)

        # Raw lots = Risk Budget / (SL Pips * Pip Value per 1 Lot)
        raw_lots = risk_budget / (sl_pips * pip_val_1_lot)
        lots = spec.round_lots(raw_lots)

        if lots < spec.min_trade_size:
            lots = spec.min_trade_size

        units = lots * spec.contract_size

        # Margin calculation: units * base_currency_in_account_currency / leverage
        rates = dict(DEFAULT_FX_RATES)
        base_to_usd = rates.get(spec.base_currency, 1.0)
        acc_to_usd = rates.get(account_currency.upper(), 1.0)
        base_in_acc = (base_to_usd / max(1e-5, acc_to_usd))

        notional_acc = units * base_in_acc
        margin_required = notional_acc / max(1, lev)
        actual_risk = lots * sl_pips * pip_val_1_lot

        # Check free margin constraint
        if margin_required > free_margin:
            # Downsize lots to fit free margin
            max_units_by_margin = free_margin * lev / max(1e-5, base_in_acc)
            max_lots_by_margin = spec.round_lots(max_units_by_margin / spec.contract_size)
            if max_lots_by_margin < spec.min_trade_size:
                return cls._make_invalid(
                    symbol,
                    f"Insufficient free margin ({account_currency} {free_margin:.2f}) for minimum lot ({spec.min_trade_size})",
                    account_currency,
                )
            lots = max_lots_by_margin
            units = lots * spec.contract_size
            notional_acc = units * base_in_acc
            margin_required = notional_acc / max(1, lev)
            actual_risk = lots * sl_pips * pip_val_1_lot

        return ForexPositionSizingResult(
            symbol=spec.symbol,
            lots=lots,
            units=units,
            stop_loss_pips=round(sl_pips, 1),
            pip_value_per_lot=round(pip_val_1_lot, 4),
            risk_budget=round(risk_budget, 2),
            actual_risk_amount=round(actual_risk, 2),
            margin_required=round(margin_required, 2),
            notional_value=round(notional_acc, 2),
            leverage_used=lev,
            account_currency=account_currency,
            is_valid=True,
        )

    @classmethod
    def _make_invalid(cls, symbol: str, reason: str, currency: str) -> ForexPositionSizingResult:
        return ForexPositionSizingResult(
            symbol=symbol,
            lots=0.0,
            units=0.0,
            stop_loss_pips=0.0,
            pip_value_per_lot=0.0,
            risk_budget=0.0,
            actual_risk_amount=0.0,
            margin_required=0.0,
            notional_value=0.0,
            leverage_used=30,
            account_currency=currency,
            is_valid=False,
            rejection_reason=reason,
        )
