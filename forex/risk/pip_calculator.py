"""Forex Pip Value & Currency Conversion Calculator.

Implements exact institutional pip value formulas:
1. Direct quote pairs (XXX/USD): Pip Value = Pip Size * Lot Size (e.g. $10.00 / standard lot)
2. Indirect quote pairs (USD/XXX): Pip Value = (Pip Size * Lot Size) / Quote Price
3. Cross quote pairs (XXX/YYY): Pip Value = (Pip Size * Lot Size) * Conversion Rate to Account Currency
4. Multi-currency conversions: USD, INR, EUR, GBP, JPY.
"""

from __future__ import annotations

import logging
from typing import Any

from forex.registry import ForexRegistry

logger = logging.getLogger("forex.risk.pips")

# Default interbank conversion rates when live rates are unavailable
DEFAULT_FX_RATES: dict[str, float] = {
    "USD": 1.0,
    "EUR": 1.08,
    "GBP": 1.30,
    "JPY": 0.0065,  # 1 JPY in USD
    "CHF": 1.15,
    "CAD": 0.72,
    "AUD": 0.65,
    "NZD": 0.60,
    "INR": 0.01183, # 1 INR in USD (84.50 INR per USD)
}


class ForexPipCalculator:
    """Calculates pip values and currency conversions for Forex positions."""

    @classmethod
    def calculate_pip_value(
        cls,
        symbol: str,
        lots: float = 1.0,
        current_price: float = 1.0,
        account_currency: str = "USD",
        conversion_rates: dict[str, float] | None = None,
    ) -> float:
        """Calculates exact pip value in the specified account currency.

        Args:
            symbol: Clean pair or canonical symbol (e.g. 'EURUSD', 'USDJPY', 'EURGBP')
            lots: Number of standard lots (1.0 = 100,000 units)
            current_price: Current market price of the pair
            account_currency: Target currency (USD, INR, EUR, GBP, JPY)
            conversion_rates: Optional live currency exchange rates to USD
        """
        spec = ForexRegistry.get(symbol)
        if not spec or current_price <= 0.0:
            return 10.0 * lots  # Safe default for 1 standard lot

        base = spec.base_currency
        quote = spec.quote_currency
        pip_size = spec.pip_size
        units = lots * spec.contract_size

        # Pip value in quote currency = units * pip_size
        pip_val_quote = units * pip_size

        rates = dict(DEFAULT_FX_RATES)
        if conversion_rates:
            rates.update(conversion_rates)

        # Convert pip value from quote currency to account currency
        acc = account_currency.upper()
        if quote == acc:
            pip_val_acc = pip_val_quote
        elif quote == "USD" and acc == "INR":
            usd_inr = 1.0 / rates.get("INR", 0.01183)
            pip_val_acc = pip_val_quote * usd_inr
        elif quote == "JPY" and acc == "USD":
            # For USD/JPY, pip_val_quote is in JPY, divide by USD/JPY price
            pip_val_acc = pip_val_quote / current_price
        elif quote == "USD" and acc == "EUR":
            pip_val_acc = pip_val_quote / rates.get("EUR", 1.08)
        elif quote == "USD" and acc == "GBP":
            pip_val_acc = pip_val_quote / rates.get("GBP", 1.30)
        elif quote != "USD" and acc == "USD":
            # Quote currency to USD
            rate_quote_to_usd = rates.get(quote, 1.0)
            pip_val_acc = pip_val_quote * rate_quote_to_usd
        else:
            # General conversion via USD intermediary
            quote_in_usd = rates.get(quote, 1.0)
            acc_in_usd = rates.get(acc, 1.0)
            pip_val_acc = (pip_val_quote * quote_in_usd) / max(1e-5, acc_in_usd)

        return round(pip_val_acc, 4)

    @classmethod
    def calculate_pnl(
        cls,
        symbol: str,
        side: str,
        entry_price: float,
        exit_price: float,
        lots: float = 1.0,
        account_currency: str = "USD",
    ) -> tuple[float, float]:
        """Calculates realized or unrealized P&L in pips and in account currency.

        Returns:
            Tuple of (pnl_pips: float, pnl_account_currency: float)
        """
        spec = ForexRegistry.get(symbol)
        if not spec or entry_price <= 0.0 or exit_price <= 0.0:
            return 0.0, 0.0

        is_buy = (side.upper() in ("BUY", "LONG"))
        price_diff = (exit_price - entry_price) if is_buy else (entry_price - exit_price)
        pnl_pips = spec.calculate_pips(price_diff)

        pip_val = cls.calculate_pip_value(
            symbol=symbol,
            lots=lots,
            current_price=exit_price,
            account_currency=account_currency,
        )
        pnl_acc = pnl_pips * (pip_val / max(0.001, lots)) * lots

        return round(pnl_pips, 2), round(pnl_acc, 2)
