"""Trading Intelligence Platform - Position Sizing Engine.

Implements Fixed Fractional, Volatility-Adjusted, and Fractional Kelly sizing algorithms.
All calculations are strictly research and simulation outputs — no live orders are placed.
"""

from __future__ import annotations

import math
from typing import Any


class PositionSizer:
    """Calculates safe, risk-managed order quantities for quantitative research and simulation."""

    @staticmethod
    def calculate_fixed_fractional_size(
        equity: float,
        entry_price: float,
        stop_loss: float,
        risk_per_trade_pct: float = 0.015,
        max_position_pct: float = 0.25,
    ) -> float:
        """Calculate order quantity such that hitting the stop loss loses exactly `risk_per_trade_pct` of equity.

        Args:
            equity: Current portfolio equity in base currency.
            entry_price: Anticipated execution price.
            stop_loss: Validated stop loss level.
            risk_per_trade_pct: Fraction of equity to risk (e.g. 0.015 = 1.5%).
            max_position_pct: Maximum position notional value as fraction of equity.

        Returns:
            Approved asset quantity (research output only).
        """
        if (
            math.isnan(equity) or math.isinf(equity) or
            math.isnan(entry_price) or math.isinf(entry_price) or
            math.isnan(stop_loss) or math.isinf(stop_loss) or
            math.isnan(risk_per_trade_pct) or math.isinf(risk_per_trade_pct) or
            math.isnan(max_position_pct) or math.isinf(max_position_pct) or
            equity <= 0 or entry_price <= 0 or stop_loss <= 0 or
            risk_per_trade_pct <= 0 or max_position_pct <= 0
        ):
            return 0.0

        risk_dollars = equity * risk_per_trade_pct
        per_unit_risk = abs(entry_price - stop_loss)

        if per_unit_risk <= 0:
            return 0.0

        # Raw risk-based size
        raw_quantity = risk_dollars / per_unit_risk

        # Cap by maximum allowable position notional value
        max_notional = equity * max_position_pct
        max_quantity = max_notional / entry_price

        final_quantity = min(raw_quantity, max_quantity)
        return round(float(final_quantity), 6)

    @staticmethod
    def calculate_volatility_adjusted_size(
        equity: float,
        entry_price: float,
        atr: float,
        target_vol_dollars: float,
        atr_multiplier: float = 1.5,
    ) -> float:
        """Calculate quantity scaling inversely with recent market ATR (research output only)."""
        if (
            math.isnan(atr) or math.isinf(atr) or
            math.isnan(entry_price) or math.isinf(entry_price) or
            math.isnan(equity) or math.isinf(equity) or
            math.isnan(target_vol_dollars) or math.isinf(target_vol_dollars) or
            atr <= 0 or entry_price <= 0 or equity <= 0 or target_vol_dollars <= 0
        ):
            return 0.0

        dollar_risk_per_unit = atr * atr_multiplier
        if dollar_risk_per_unit <= 0 or math.isnan(dollar_risk_per_unit) or math.isinf(dollar_risk_per_unit):
            return 0.0
        quantity = target_vol_dollars / dollar_risk_per_unit
        return round(float(quantity), 6)

    @staticmethod
    def calculate_fractional_kelly(
        win_rate: float,
        payoff_ratio: float,
        fraction: float = 0.25,
    ) -> float:
        """Compute cautious fractional Kelly criterion (typically quarter-Kelly).

        Kelly formula: f* = (p * b - q) / b
        where p = win rate, q = 1 - p, b = payoff ratio (win/loss).
        """
        if (
            math.isnan(win_rate) or math.isinf(win_rate) or
            math.isnan(payoff_ratio) or math.isinf(payoff_ratio) or
            math.isnan(fraction) or math.isinf(fraction) or
            payoff_ratio <= 0 or win_rate <= 0 or win_rate >= 1.0 or fraction <= 0
        ):
            return 0.0

        q = 1.0 - win_rate
        full_kelly = (win_rate * payoff_ratio - q) / payoff_ratio

        if full_kelly <= 0:
            return 0.0

        # Apply fraction e.g. 0.25 for quarter-kelly safety buffer
        safe_kelly = full_kelly * fraction
        # Hard ceiling at 5% of equity
        return round(min(0.05, safe_kelly), 4)

    @classmethod
    def calculate_research_position_envelope(
        cls,
        equity: float,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        atr: float,
        fee_rate: float = 0.0003,
        slippage_rate: float = 0.0005,
        risk_per_trade_pct: float = 0.015,
        max_position_pct: float = 0.25,
    ) -> dict[str, Any]:
        """Comprehensive research position sizing and transaction cost friction analysis.

        Returns an analytical sizing summary for backtesting and risk research.
        DOES NOT execute trades or simulate fills.
        """
        # Validate inputs
        if (
            math.isnan(equity) or math.isinf(equity) or equity <= 0 or
            math.isnan(entry_price) or math.isinf(entry_price) or entry_price <= 0 or
            math.isnan(stop_loss) or math.isinf(stop_loss) or stop_loss <= 0 or
            math.isnan(take_profit) or math.isinf(take_profit) or take_profit <= 0
        ):
            return {
                "is_valid": False,
                "reason": "Non-numeric or non-positive price/equity inputs",
                "is_research_output": True,
            }

        sl_distance = abs(entry_price - stop_loss)
        tp_distance = abs(take_profit - entry_price)

        if sl_distance <= 0:
            return {
                "is_valid": False,
                "reason": "Stop loss distance is zero",
                "is_research_output": True,
            }

        fixed_size = cls.calculate_fixed_fractional_size(
            equity=equity,
            entry_price=entry_price,
            stop_loss=stop_loss,
            risk_per_trade_pct=risk_per_trade_pct,
            max_position_pct=max_position_pct,
        )

        target_vol_dollars = equity * risk_per_trade_pct
        vol_adj_size = cls.calculate_volatility_adjusted_size(
            equity=equity,
            entry_price=entry_price,
            atr=atr if (atr > 0 and math.isfinite(atr)) else sl_distance,
            target_vol_dollars=target_vol_dollars,
        )

        # Transaction cost and friction analysis
        friction_rate = 2.0 * (fee_rate + slippage_rate)
        friction_cost_per_unit = entry_price * friction_rate
        total_friction_dollars = friction_cost_per_unit * fixed_size
        net_reward_per_unit = tp_distance - friction_cost_per_unit
        net_rr = net_reward_per_unit / sl_distance if sl_distance > 0 else 0.0

        return {
            "is_valid": True,
            "fixed_fractional_quantity": fixed_size,
            "volatility_adjusted_quantity": vol_adj_size,
            "notional_exposure": round(fixed_size * entry_price, 2),
            "effective_leverage": round((fixed_size * entry_price) / equity, 4),
            "gross_risk_reward_ratio": round(tp_distance / sl_distance, 4),
            "net_risk_reward_ratio": round(net_rr, 4),
            "roundtrip_friction_cost_dollars": round(total_friction_dollars, 4),
            "friction_drag_pct": round((friction_cost_per_unit / tp_distance) * 100.0, 2) if tp_distance > 0 else 100.0,
            "is_research_output": True,
        }
