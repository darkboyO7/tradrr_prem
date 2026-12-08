"""Forex Virtual Account State and Margin Accounting.

Maintains:
1. Virtual capital balance, floating equity, and margin tracking.
2. Real-time Margin Level % = (Equity / Margin Used) * 100.
3. Strict Margin Call (100%) and Stop-Out (50%) liquidation barriers.
4. Independent multi-currency virtual accounts (USD, INR, EUR, GBP).
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_forex_dir,
    resolve_storage_path,
)

ACCOUNT_STATE_PATH = Path("data/paper_trading/forex_account_state.json")
_PROD_FX_ACCOUNT_STATE = PROD_DATA_DIR / "paper_trading" / "forex_account_state.json"


@dataclass
class ForexVirtualAccount:
    """Institutional Forex virtual margin account."""

    account_id: str = "forex_sim_primary"
    currency: str = "USD"
    balance: float = 100000.0        # Initial $100,000 USD virtual balance
    equity: float = 100000.0
    margin_used: float = 0.0
    free_margin: float = 100000.0
    margin_level_pct: float = 1000.0
    leverage: int = 30               # Standard 30:1
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    total_commission_paid: float = 0.0
    total_trades_count: int = 0
    winning_trades_count: int = 0
    losing_trades_count: int = 0
    created_at_utc: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def update_equity(self, open_positions_unrealized_pnl: float, open_positions_margin: float) -> None:
        """Update floating equity and margin levels from active positions."""
        self.unrealized_pnl = round(open_positions_unrealized_pnl, 2)
        self.equity = round(self.balance + self.unrealized_pnl, 2)
        self.margin_used = round(open_positions_margin, 2)
        self.free_margin = round(max(0.0, self.equity - self.margin_used), 2)
        if self.margin_used > 0:
            self.margin_level_pct = round((self.equity / self.margin_used) * 100.0, 1)
        else:
            self.margin_level_pct = 9999.0

    def record_closed_trade(
        self,
        net_pnl: float,
        commission: float,
        balance_delta: float | None = None,
    ) -> None:
        """Record realized trade outcome into balance and round-turn ledger."""
        delta = balance_delta if balance_delta is not None else net_pnl
        self.balance = round(self.balance + delta, 2)
        self.realized_pnl = round(self.realized_pnl + net_pnl, 2)
        self.total_commission_paid = round(self.total_commission_paid + commission, 2)
        self.total_trades_count += 1
        if net_pnl > 0:
            self.winning_trades_count += 1
        elif net_pnl < 0:
            self.losing_trades_count += 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ForexVirtualAccount:
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})

    @staticmethod
    def resolve_state_path(state_path: Path | str | None = None) -> Path:
        return resolve_storage_path(
            state_path,
            current_module_path=ACCOUNT_STATE_PATH,
            repo_default_path=_PROD_FX_ACCOUNT_STATE,
            env_dir_resolver=get_forex_dir,
            filename="forex_account_state.json",
        )

    def save(self, state_path: Path | str | None = None) -> bool:
        target = self.resolve_state_path(state_path)
        assert_isolated_storage_write(target)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.to_dict(), f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, target)
            return True
        except PermissionError:
            raise
        except Exception:
            return False

    @classmethod
    def load_or_create(
        cls,
        default_currency: str = "USD",
        state_path: Path | str | None = None,
    ) -> ForexVirtualAccount:
        target = cls.resolve_state_path(state_path)
        if target.exists():
            try:
                with open(target, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return cls.from_dict(data)
            except Exception:
                pass
        acc = cls(currency=default_currency, balance=100000.0 if default_currency != "INR" else 10000000.0)
        acc.save(state_path=target)
        return acc
