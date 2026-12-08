"""Trading Intelligence Platform - Paper Trading Performance Reporter.

Generates isolated performance reports for prospective simulated paper trading.
Strictly separated from production model evaluation and historical backtests.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.storage_paths import assert_isolated_storage_write, resolve_paper_file
from paper_trading.engine import PaperTradingEngine
from paper_trading.models import OrderStatus, PaperOrder, PaperPosition

DEFAULT_REPORT_PATH = Path("data/paper_trading/paper_performance_report.json")


class PaperTradingReporter:
    """Computes comprehensive performance statistics for paper trading sessions."""

    def __init__(self, engine: PaperTradingEngine | None = None, report_path: Path | str | None = None) -> None:
        self.engine = engine or PaperTradingEngine.get_instance()
        self.report_path = report_path

    def generate_report(self) -> dict[str, Any]:
        """Aggregate trade metrics, P&L, risk violations, and regime performance."""
        closed_positions = self.engine.closed_positions
        orders = self.engine.orders

        total_orders = len(orders)
        filled_orders = sum(1 for o in orders if o.status == OrderStatus.FILLED)
        rejected_orders = sum(1 for o in orders if o.status == OrderStatus.REJECTED)
        cancelled_orders = sum(1 for o in orders if o.status == OrderStatus.CANCELLED)
        pending_orders = len(self.engine.pending_orders)

        # Closed position PnL statistics
        wins = [p.realized_pnl for p in closed_positions if p.realized_pnl > 0]
        losses = [p.realized_pnl for p in closed_positions if p.realized_pnl < 0]
        flats = [p.realized_pnl for p in closed_positions if p.realized_pnl == 0]

        total_closed = len(closed_positions)
        win_count = len(wins)
        loss_count = len(losses)
        win_rate = (win_count / total_closed) if total_closed > 0 else 0.0

        gross_profit = sum(wins)
        gross_loss = abs(sum(losses))
        net_pnl = gross_profit - gross_loss

        avg_win = (sum(wins) / win_count) if win_count > 0 else 0.0
        avg_loss = (sum(losses) / loss_count) if loss_count > 0 else 0.0
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (999.0 if gross_profit > 0 else 0.0)

        # Expectancy = (Win Rate * Avg Win) - (Loss Rate * Avg Loss)
        loss_rate = (loss_count / total_closed) if total_closed > 0 else 0.0
        expectancy = (win_rate * avg_win) - (loss_rate * abs(avg_loss))

        # Costs
        total_fees = self.engine.total_fees
        total_slippage = self.engine.total_slippage

        # Performance by instrument
        by_instrument: dict[str, dict[str, Any]] = {}
        for p in closed_positions:
            sym = p.canonical_symbol or p.symbol
            if sym not in by_instrument:
                by_instrument[sym] = {"trades": 0, "wins": 0, "realized_pnl": 0.0, "fees": 0.0}
            by_instrument[sym]["trades"] += 1
            if p.realized_pnl > 0:
                by_instrument[sym]["wins"] += 1
            by_instrument[sym]["realized_pnl"] = round(by_instrument[sym]["realized_pnl"] + p.realized_pnl, 2)
            by_instrument[sym]["fees"] = round(by_instrument[sym]["fees"] + p.fees_paid, 2)

        # Performance by regime (approximated by market hours / session)
        by_exchange: dict[str, dict[str, Any]] = {}
        for p in closed_positions:
            exch = p.exchange or "NSE"
            if exch not in by_exchange:
                by_exchange[exch] = {"trades": 0, "wins": 0, "realized_pnl": 0.0}
            by_exchange[exch]["trades"] += 1
            if p.realized_pnl > 0:
                by_exchange[exch]["wins"] += 1
            by_exchange[exch]["realized_pnl"] = round(by_exchange[exch]["realized_pnl"] + p.realized_pnl, 2)

        # Rejection reasons breakdown
        rejections: dict[str, int] = {}
        for o in orders:
            if o.status == OrderStatus.REJECTED and o.rejection_code:
                rejections[o.rejection_code] = rejections.get(o.rejection_code, 0) + 1

        report = {
            "metadata": {
                "generated_at": datetime.now(UTC).isoformat(),
                "mode": "PAPER_TRADING_SIMULATED",
                "real_money_trading": False,
                "initial_capital": self.engine.initial_cash,
                "current_equity": self.engine.equity,
                "cash_balance": self.engine.cash,
                "buying_power": self.engine.buying_power,
            },
            "order_summary": {
                "total_orders": total_orders,
                "filled_orders": filled_orders,
                "rejected_orders": rejected_orders,
                "cancelled_orders": cancelled_orders,
                "pending_orders": pending_orders,
                "fill_rate": round(filled_orders / total_orders, 4) if total_orders > 0 else 0.0,
            },
            "performance_metrics": {
                "total_closed_trades": total_closed,
                "win_count": win_count,
                "loss_count": loss_count,
                "flat_count": len(flats),
                "win_rate": round(win_rate, 4),
                "gross_profit": round(gross_profit, 2),
                "gross_loss": round(gross_loss, 2),
                "net_pnl": round(net_pnl, 2),
                "avg_win": round(avg_win, 2),
                "avg_loss": round(avg_loss, 2),
                "profit_factor": round(profit_factor, 2),
                "net_expectancy": round(expectancy, 2),
                "max_drawdown_pct": self.engine.max_drawdown_pct,
                "daily_pnl": self.engine.daily_pnl,
                "daily_return_pct": self.engine.daily_return_pct,
                "cumulative_return_pct": self.engine.cumulative_return_pct,
            },
            "costs_and_slippage": {
                "total_commissions_paid": total_fees,
                "total_slippage_incurred": total_slippage,
                "combined_friction": round(total_fees + total_slippage, 2),
            },
            "risk_and_exposure": {
                "open_positions_count": len(self.engine.positions),
                "max_open_positions_limit": self.engine.max_open_positions,
                "current_open_risk": self.engine.open_positions_risk,
                "current_open_risk_pct": self.engine.open_positions_risk_pct,
                "max_portfolio_risk_limit_pct": self.engine.max_total_risk_pct,
                "daily_loss_limit_pct": self.engine.max_daily_loss_pct,
                "exposure_by_instrument": self.engine.exposure_by_instrument,
                "exposure_by_exchange": self.engine.exposure_by_exchange,
                "rejection_violations": rejections,
            },
            "performance_by_instrument": by_instrument,
            "performance_by_exchange": by_exchange,
        }

        # Save to disk
        target_report = resolve_paper_file(
            "paper_performance_report.json",
            self.report_path,
            current_module_path=DEFAULT_REPORT_PATH,
            storage_dir=getattr(self.engine, "storage_dir", None),
        )
        try:
            assert_isolated_storage_write(target_report)
            target_report.parent.mkdir(parents=True, exist_ok=True)
            with open(target_report, "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2)
        except PermissionError:
            raise
        except Exception as exc:
            pass

        return report

    def generate_markdown_report(self) -> str:
        """Format the report into clean GitHub-flavored markdown."""
        rep = self.generate_report()
        meta = rep.get("metadata", {})
        orders = rep.get("order_summary", {})
        perf = rep.get("performance_metrics", {})
        costs = rep.get("costs_and_slippage", {})
        risk = rep.get("risk_and_exposure", {})

        md = [
            "# Paper Trading Performance Report",
            f"**Generated:** {meta.get('generated_at', '')}",
            f"**Mode:** {meta.get('mode', 'PAPER_TRADING_SIMULATED')} (Real Money Trading: False)",
            "",
            "## 1. Capital & Equity",
            f"- **Initial Capital:** INR {meta.get('initial_capital', 0.0):,.2f}",
            f"- **Current Equity:** INR {meta.get('current_equity', 0.0):,.2f}",
            f"- **Cash Balance:** INR {meta.get('cash_balance', 0.0):,.2f}",
            f"- **Buying Power:** INR {meta.get('buying_power', 0.0):,.2f}",
            "",
            "## 2. Order Summary",
            f"- **Total Submitted Orders:** {orders.get('total_orders', 0)}",
            f"- **Filled Orders:** {orders.get('filled_orders', 0)}",
            f"- **Pending Orders:** {orders.get('pending_orders', 0)}",
            f"- **Cancelled Orders:** {orders.get('cancelled_orders', 0)}",
            f"- **Rejected Orders:** {orders.get('rejected_orders', 0)}",
            "",
            "## 3. Performance Metrics",
            f"- **Total Closed Trades:** {perf.get('total_closed_trades', 0)}",
            f"- **Win Rate:** {perf.get('win_rate', 0.0) * 100:.2f}% ({perf.get('win_count', 0)} wins, {perf.get('loss_count', 0)} losses)",
            f"- **Gross Profit:** INR {perf.get('gross_profit', 0.0):,.2f}",
            f"- **Gross Loss:** INR {perf.get('gross_loss', 0.0):,.2f}",
            f"- **Net P&L:** INR {perf.get('net_pnl', 0.0):,.2f}",
            f"- **Profit Factor:** {perf.get('profit_factor', 0.0):.2f}",
            f"- **Net Expectancy:** INR {perf.get('net_expectancy', 0.0):,.2f}",
            f"- **Max Drawdown:** {perf.get('max_drawdown_pct', 0.0):.2f}%",
            f"- **Daily Return:** {perf.get('daily_return_pct', 0.0):.2f}%",
            f"- **Cumulative Return:** {perf.get('cumulative_return_pct', 0.0):.2f}%",
            "",
            "## 4. Friction (Fees & Slippage)",
            f"- **Total Commissions/Fees:** INR {costs.get('total_commissions_paid', 0.0):,.2f}",
            f"- **Total Slippage Incurred:** INR {costs.get('total_slippage_incurred', 0.0):,.2f}",
            f"- **Combined Friction:** INR {costs.get('combined_friction', 0.0):,.2f}",
            "",
            "## 5. Risk & Exposure Status",
            f"- **Open Positions:** {risk.get('open_positions_count', 0)} / {risk.get('max_open_positions_limit', 5)}",
            f"- **Current Portfolio Risk:** INR {risk.get('current_open_risk', 0.0):,.2f} ({risk.get('current_open_risk_pct', 0.0) * 100:.2f}% / max {risk.get('max_portfolio_risk_limit_pct', 0.02) * 100:.1f}%)",
            f"- **Daily Loss Limit:** {risk.get('daily_loss_limit_pct', 0.02) * 100:.1f}%",
            "",
        ]
        return "\n".join(md)

