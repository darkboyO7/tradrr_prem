"""Forex Paper Execution Engine.

Simulates:
1. Bid/Ask-aware fills (BUY fills at Ask + slippage; SELL fills at Bid - slippage).
2. Commission deduction ($3.00 per standard lot side = $6.00 round-turn).
3. Live mark-to-market floating P&L and margin checks.
4. Automatic Stop Loss and Take Profit execution.
5. Persistent JSON/JSONL state with safe recovery on application restart.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.config import settings
from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_forex_dir,
    paths_equal,
    resolve_replay_db_path,
    resolve_storage_path,
)
from core.tokens import (
    RiskApprovalToken,
    TokenReplayCache,
    assert_risk_token_policy_enforced,
    is_quarantined_symbol,
    verify_risk_token_for_order,
)
from forex.providers.manager import ForexProviderManager, validate_forex_quote_for_execution
from forex.paper.account import ACCOUNT_STATE_PATH, ForexVirtualAccount
from forex.providers.manager import ForexProviderManager
from forex.registry import ForexRegistry
from forex.risk.pip_calculator import ForexPipCalculator
from forex.risk.position_sizing import ForexPositionSizer

logger = logging.getLogger("forex.paper.execution")

POSITIONS_FILE = Path("data/paper_trading/forex_paper_positions.json")
ORDERS_LEDGER_FILE = Path("data/paper_trading/forex_paper_ledger.jsonl")
_PROD_FX_POSITIONS_FILE = PROD_DATA_DIR / "paper_trading" / "forex_paper_positions.json"
_PROD_FX_ORDERS_LEDGER_FILE = PROD_DATA_DIR / "paper_trading" / "forex_paper_ledger.jsonl"


@dataclass
class ForexPaperPosition:
    """Represents an open simulated Forex position."""

    position_id: str
    symbol: str                     # e.g. "EURUSD"
    canonical_symbol: str           # e.g. "FX:EURUSD"
    side: str                       # "BUY" or "SELL"
    lots: float                     # e.g. 1.0 (standard lot)
    units: float                    # e.g. 100,000
    entry_price: float
    current_price: float
    stop_loss: float | None
    take_profit: float | None
    margin_used: float
    commission_paid: float
    account_currency: str
    unrealized_pnl_pips: float = 0.0
    unrealized_pnl_acc: float = 0.0
    opened_at_utc: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    prediction_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ForexPaperPosition:
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


class ForexPaperTradingEngine:
    """Execution engine for simulated Forex trading."""

    _instance: ForexPaperTradingEngine | None = None
    _singleton_lock = threading.Lock()

    def __init__(
        self,
        positions_file: Path | str | None = None,
        orders_ledger_file: Path | str | None = None,
        account_state_path: Path | str | None = None,
        storage_dir: Path | str | None = None,
        replay_db_path: Path | str | None = None,
        replay_cache: TokenReplayCache | None = None,
    ) -> None:
        self._lock = threading.RLock()
        eff_dir = Path(storage_dir) if storage_dir is not None else None
        self.positions_file = resolve_storage_path(
            positions_file if positions_file is not None else ((eff_dir / "forex_paper_positions.json") if eff_dir else None),
            current_module_path=POSITIONS_FILE,
            repo_default_path=_PROD_FX_POSITIONS_FILE,
            env_dir_resolver=get_forex_dir,
            filename="forex_paper_positions.json",
        )
        self.orders_ledger_file = resolve_storage_path(
            orders_ledger_file if orders_ledger_file is not None else ((eff_dir / "forex_paper_ledger.jsonl") if eff_dir else None),
            current_module_path=ORDERS_LEDGER_FILE,
            repo_default_path=_PROD_FX_ORDERS_LEDGER_FILE,
            env_dir_resolver=get_forex_dir,
            filename="forex_paper_ledger.jsonl",
        )
        self.account_state_path: Path | None = (
            Path(account_state_path)
            if account_state_path is not None
            else ((eff_dir / "forex_account_state.json") if eff_dir is not None else None)
        )
        self.replay_cache: TokenReplayCache | None = replay_cache
        if replay_db_path is not None:
            self.replay_db_path: Path | None = Path(replay_db_path)
        elif eff_dir is not None:
            self.replay_db_path = eff_dir / "token_replay.db"
        else:
            self.replay_db_path = None
        self.account = ForexVirtualAccount.load_or_create(state_path=self.account_state_path)
        self.positions: dict[str, ForexPaperPosition] = {}
        self.slippage_pips: float = 0.2
        self.commission_per_lot: float = 3.0  # $3.00 per standard lot per side
        self._provider_mgr = ForexProviderManager.get_instance()
        self._load_positions()

    @classmethod
    def get_instance(
        cls,
        *,
        storage_dir: Path | str | None = None,
        replay_db_path: Path | str | None = None,
        replay_cache: TokenReplayCache | None = None,
    ) -> ForexPaperTradingEngine:
        with cls._singleton_lock:
            eff_dir = Path(storage_dir) if storage_dir is not None else None
            desired_pos = resolve_storage_path(
                (eff_dir / "forex_paper_positions.json") if eff_dir else None,
                current_module_path=POSITIONS_FILE,
                repo_default_path=_PROD_FX_POSITIONS_FILE,
                env_dir_resolver=get_forex_dir,
                filename="forex_paper_positions.json",
            )
            desired_led = resolve_storage_path(
                (eff_dir / "forex_paper_ledger.jsonl") if eff_dir else None,
                current_module_path=ORDERS_LEDGER_FILE,
                repo_default_path=_PROD_FX_ORDERS_LEDGER_FILE,
                env_dir_resolver=get_forex_dir,
                filename="forex_paper_ledger.jsonl",
            )
            desired_replay = (
                Path(replay_db_path)
                if replay_db_path is not None
                else (
                    (eff_dir / "token_replay.db")
                    if eff_dir is not None
                    else resolve_replay_db_path(None, settings_path=getattr(settings, "RISK_TOKEN_REPLAY_DB_PATH", None))
                )
            )
            if cls._instance is not None:
                cur_replay = (
                    cls._instance.replay_db_path
                    if cls._instance.replay_db_path is not None
                    else resolve_replay_db_path(None, settings_path=getattr(settings, "RISK_TOKEN_REPLAY_DB_PATH", None))
                )
                if (
                    not paths_equal(cls._instance.positions_file, desired_pos)
                    or not paths_equal(cls._instance.orders_ledger_file, desired_led)
                    or not paths_equal(cur_replay, desired_replay)
                ):
                    cls._instance = None
            if cls._instance is None:
                cls._instance = cls(
                    storage_dir=storage_dir,
                    replay_db_path=replay_db_path,
                    replay_cache=replay_cache,
                )
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._singleton_lock:
            cls._instance = None

    def _load_positions(self) -> None:
        """Load open positions from persistent file on startup."""
        if self.positions_file.exists():
            try:
                with open(self.positions_file, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                    for pid, pdata in raw.items():
                        self.positions[pid] = ForexPaperPosition.from_dict(pdata)
            except Exception as exc:
                logger.error("Failed to load forex positions: %s", exc)

    def _save_positions(self) -> None:
        """Persist open positions to disk atomically."""
        assert_isolated_storage_write(self.positions_file)
        try:
            self.positions_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.positions_file.with_name(
                f".{self.positions_file.name}.{os.getpid()}.tmp"
            )
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump({pid: p.to_dict() for pid, p in self.positions.items()}, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.positions_file)
        except PermissionError:
            raise
        except Exception as exc:
            logger.error("Failed to save forex positions: %s", exc)

    def _append_ledger(self, order_event: dict[str, Any]) -> None:
        """Log order event to append-only JSONL ledger."""
        assert_isolated_storage_write(self.orders_ledger_file)
        try:
            self.orders_ledger_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.orders_ledger_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(order_event) + "\n")
                f.flush()
                os.fsync(f.fileno())
        except PermissionError:
            raise
        except Exception as exc:
            logger.error("Failed to append forex ledger: %s", exc)

    def open_position(
        self,
        symbol: str,
        side: str,
        lots: float = 0.1,
        order_type: str = "MARKET",
        limit_price: float | None = None,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        prediction_id: str = "",
        risk_token: RiskApprovalToken | None = None,
        require_risk_token: bool | None = None,
    ) -> tuple[bool, ForexPaperPosition | None, str]:
        """Execute and open a new simulated Forex position."""
        with self._lock:
            quarantined, q_reason = is_quarantined_symbol(symbol)
            if quarantined:
                return (
                    False,
                    None,
                    f"REJECTED (QUOTEX_EXECUTION_QUARANTINED): {q_reason} Quotex instruments are strictly quarantined from execution.",
                )

            try:
                assert_risk_token_policy_enforced()
            except PermissionError as exc:
                return False, None, f"REJECTED (RISK_POLICY_DISABLED): {exc}"

            if require_risk_token is False:
                return (
                    False,
                    None,
                    "Order rejected (TOKEN_BYPASS_PROHIBITED): Disabling mandatory "
                    "RiskApprovalToken enforcement (require_risk_token=False) is prohibited.",
                )

            spec = ForexRegistry.get(symbol)
            if not spec:
                return False, None, f"Unsupported Forex symbol: {symbol}"

            if not ForexRegistry.is_autonomous_trading_eligible(spec.symbol):
                whitelist_str = ", ".join(sorted(ForexRegistry.AUTONOMOUS_FOREX_WHITELIST))
                return (
                    False,
                    None,
                    f"REJECTED: Pair '{spec.symbol}' is not eligible for autonomous Forex paper trading. Whitelist: [{whitelist_str}]",
                )

            side_clean = side.strip().upper()
            if side_clean not in ("BUY", "SELL"):
                return False, None, f"Invalid order side: {side}"

            if risk_token is None:
                return False, None, "Order rejected: Missing mandatory RiskApprovalToken."

            if not isinstance(risk_token, RiskApprovalToken):
                return False, None, "Order rejected: Token is not a valid RiskApprovalToken instance."

            # Fetch live quote and enforce strict FX feed-quality gate before execution
            quote = self._provider_mgr.fetch_live_quote(spec.symbol)
            q_ok, q_code, q_msg = validate_forex_quote_for_execution(
                quote=quote,
                spec=spec,
                provider_mgr=self._provider_mgr,
            )
            if not q_ok or quote is None:
                return False, None, f"REJECTED ({q_code}): {q_msg}"

            # Sizing & Unit Contract Check (canonical BASE_CURRENCY_UNITS == lots * contract_size)
            sizing = ForexPositionSizer.calculate_order_sizing(
                symbol=spec.symbol,
                entry_price=quote.mid,
                stop_loss_price=stop_loss or (
                    quote.mid - spec.calculate_price_from_pips(20)
                    if side_clean == "BUY"
                    else quote.mid + spec.calculate_price_from_pips(20)
                ),
                account_equity=self.account.equity,
                free_margin=self.account.free_margin,
                account_currency=self.account.currency,
            )
            if lots is not None and float(lots) < 0:
                return False, None, f"Invalid negative lot size ({lots})."

            requested_lots = float(lots) if (lots is not None and float(lots) > 0) else sizing.lots
            if not sizing.is_valid and (lots is None or float(lots) <= 0):
                return False, None, f"Risk sizing rejection: {sizing.rejection_reason}"

            final_lots = spec.round_lots(requested_lots)
            if final_lots < spec.min_trade_size:
                return False, None, f"Lot size ({lots}) below minimum ({spec.min_trade_size})"

            order_units = spec.lots_to_units(final_lots)

            # Commission: $3 per standard lot; verify margin BEFORE burning replay token
            comm = round(self.commission_per_lot * final_lots, 2)
            base_margin = (
                sizing.margin_required
                if sizing.is_valid and sizing.lots > 0
                else (order_units * quote.mid / max(1, spec.max_leverage))
            )
            margin_req = round(base_margin * (final_lots / max(0.01, sizing.lots if sizing.lots > 0 else final_lots)), 2)

            if (margin_req + comm) > self.account.free_margin:
                return False, None, (
                    f"Insufficient free margin + commission ({self.account.currency} "
                    f"{self.account.free_margin:.2f} < required {margin_req + comm:.2f})"
                )

            # Atomic Cryptographic Risk Token Verification & Consumption under BASE_CURRENCY_UNITS contract
            valid, code, msg = verify_risk_token_for_order(
                token=risk_token,
                order_symbol=spec.canonical_symbol,
                order_action=side_clean,
                order_quantity=order_units,
                order_price=quote.mid,
                consume=True,
                order_quantity_unit="BASE_CURRENCY_UNITS",
                order_type="MARKET",
                order_account_id=self.account.account_id,
                order_currency=self.account.currency,
                replay_cache=self.replay_cache,
                replay_db_path=self.replay_db_path,
            )
            if not valid:
                return False, None, f"Risk Token Rejection ({code}): {msg}"

            # Realistic execution pricing (BUY fills at Ask, SELL fills at Bid + slippage)
            slip_delta = spec.calculate_price_from_pips(self.slippage_pips)
            if side_clean == "BUY":
                fill_price = spec.round_price(quote.ask + slip_delta)
            else:
                fill_price = spec.round_price(quote.bid - slip_delta)

            # Debit opening commission from cash balance immediately at entry
            self.account.balance = round(self.account.balance - comm, 2)
            self.account.total_commission_paid = round(self.account.total_commission_paid + comm, 2)

            pid = f"fx_pos_{uuid.uuid4().hex[:8]}"
            pos = ForexPaperPosition(
                position_id=pid,
                symbol=spec.symbol,
                canonical_symbol=spec.canonical_symbol,
                side=side_clean,
                lots=final_lots,
                units=order_units,
                entry_price=fill_price,
                current_price=fill_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                margin_used=margin_req,
                commission_paid=comm,
                account_currency=self.account.currency,
                prediction_id=prediction_id,
            )

            self.positions[pid] = pos
            self._save_positions()
            self._recalculate_account()

            # Record in order ledger
            event = {
                "event": "ORDER_FILLED",
                "position_id": pid,
                "symbol": spec.symbol,
                "side": side_clean,
                "lots": final_lots,
                "fill_price": fill_price,
                "commission": comm,
                "margin_used": margin_req,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "prediction_id": prediction_id,
                "timestamp_utc": datetime.now(UTC).isoformat(),
            }
            self._append_ledger(event)

            logger.info("Forex paper position opened: %s %s %.2f lots @ %.5f", pid, side_clean, final_lots, fill_price)
            return True, pos, "Order executed successfully."

    def close_position(
        self,
        position_id: str,
        exit_reason: str = "MANUAL_CLOSE",
        lots: float | None = None,
    ) -> tuple[bool, float, str]:
        """Close an active position (full or partial lots) and realize P&L."""
        with self._lock:
            if position_id not in self.positions:
                return False, 0.0, f"Position {position_id} not found."

            pos = self.positions[position_id]
            spec = ForexRegistry.get(pos.symbol)

            if lots is not None:
                if lots <= 0 or lots > pos.lots + 1e-6:
                    return False, 0.0, f"Invalid partial close lot quantity ({lots}) for position lots ({pos.lots})."
                close_lots = pos.lots if lots >= pos.lots - 1e-6 else (spec.round_lots(lots) if spec else round(lots, 2))
                if close_lots <= 0:
                    return False, 0.0, f"Close lot size ({lots}) rounds below minimum lot increment."
            else:
                close_lots = pos.lots

            is_partial = close_lots < (pos.lots - 1e-6)
            close_fraction = close_lots / pos.lots
            quote = self._provider_mgr.fetch_live_quote(pos.symbol)

            # Require valid, non-stale bid/ask exit quote — never fall back to stale/unavailable prices
            if spec is not None:
                q_ok, q_code, q_msg = validate_forex_quote_for_execution(
                    quote=quote,
                    spec=spec,
                    provider_mgr=None,
                )
                if not q_ok or quote is None:
                    return False, 0.0, f"Cannot close {pos.symbol} ({q_code}): {q_msg}"
            elif (
                not quote
                or not isinstance(getattr(quote, "bid", None), (int, float))
                or not isinstance(getattr(quote, "ask", None), (int, float))
                or not math.isfinite(float(quote.bid))
                or not math.isfinite(float(quote.ask))
                or quote.bid <= 0
                or quote.ask < quote.bid
                or getattr(quote, "is_stale", False)
            ):
                return False, 0.0, f"Cannot close {pos.symbol}: Exit quote unavailable or invalid."

            # Exit fill price (BUY closes at Bid, SELL closes at Ask)
            slip_delta = spec.calculate_price_from_pips(self.slippage_pips) if spec else 0.00002
            if pos.side == "BUY":
                exit_price = quote.bid - slip_delta
            else:
                exit_price = quote.ask + slip_delta

            pnl_pips, gross_pnl = ForexPipCalculator.calculate_pnl(
                symbol=pos.symbol,
                side=pos.side,
                entry_price=pos.entry_price,
                exit_price=exit_price,
                lots=close_lots,
                account_currency=pos.account_currency,
            )

            closing_comm = round(self.commission_per_lot * close_lots, 2)
            apportion_open_comm = round(pos.commission_paid * close_fraction, 2)
            tot_comm = round(apportion_open_comm + closing_comm, 2)
            # Round-turn net P&L reflects BOTH apportioned entry commission and closing commission.
            # Since entry commission was already debited from balance at open_position(),
            # close cashflow credits gross_pnl - closing_comm so balance == initial + sum(net_pnl).
            net_pnl = round(gross_pnl - tot_comm, 2)
            close_cashflow = round(gross_pnl - closing_comm, 2)

            # Update account balance, realized_pnl, and commission ledger
            self.account.record_closed_trade(
                net_pnl=net_pnl,
                commission=closing_comm,
                balance_delta=close_cashflow,
            )

            if is_partial:
                remaining_lots = round(pos.lots - close_lots, 2)
                pos.lots = remaining_lots
                pos.units = spec.lots_to_units(remaining_lots) if spec else round(pos.units * (1.0 - close_fraction), 6)
                pos.margin_used = round(pos.margin_used * (1.0 - close_fraction), 2)
                pos.commission_paid = round(max(0.0, pos.commission_paid - apportion_open_comm), 2)
                if exit_price > 0:
                    _, rem_unr = ForexPipCalculator.calculate_pnl(
                        symbol=pos.symbol,
                        side=pos.side,
                        entry_price=pos.entry_price,
                        exit_price=exit_price,
                        lots=pos.lots,
                        account_currency=pos.account_currency,
                    )
                    pos.unrealized_pnl_acc = rem_unr
            else:
                del self.positions[position_id]

            self._save_positions()
            self._recalculate_account()

            # Record event
            event = {
                "event": "POSITION_PARTIALLY_CLOSED" if is_partial else "POSITION_CLOSED",
                "position_id": position_id,
                "symbol": pos.symbol,
                "side": pos.side,
                "lots": close_lots,
                "units": spec.lots_to_units(close_lots) if spec else round(close_lots * 100000.0, 2),
                "remaining_lots": 0.0 if not is_partial else pos.lots,
                "entry_price": pos.entry_price,
                "exit_price": round(exit_price, 5),
                "exit_reason": exit_reason,
                "pnl_pips": pnl_pips,
                "net_pnl": net_pnl,
                "total_commission": tot_comm,
                "timestamp_utc": datetime.now(UTC).isoformat(),
            }
            self._append_ledger(event)

            logger.info("Forex paper position %s: %s (%.2f lots) | PnL: %s %.2f (%+.1f pips)",
                        "partially closed" if is_partial else "closed",
                        position_id, close_lots, pos.account_currency, net_pnl, pnl_pips)
            return True, net_pnl, f"Position {'partially ' if is_partial else ''}closed ({exit_reason}): P&L {pos.account_currency} {net_pnl:+.2f}"

    def update_ticks(self) -> list[str]:
        """Poll latest market prices for all open positions and evaluate SL/TP triggers."""
        closed_events: list[str] = []
        with self._lock:
            for pid, pos in list(self.positions.items()):
                spec = ForexRegistry.get(pos.symbol)
                quote = self._provider_mgr.fetch_live_quote(pos.symbol)
                if not quote or quote.bid <= 0 or quote.ask <= 0:
                    continue

                curr_p = quote.bid if pos.side == "BUY" else quote.ask
                pos.current_price = curr_p

                pnl_pips, pnl_acc = ForexPipCalculator.calculate_pnl(
                    symbol=pos.symbol,
                    side=pos.side,
                    entry_price=pos.entry_price,
                    exit_price=curr_p,
                    lots=pos.lots,
                    account_currency=pos.account_currency,
                )
                pos.unrealized_pnl_pips = pnl_pips
                pos.unrealized_pnl_acc = pnl_acc

                # Stop Loss Trigger
                if pos.stop_loss is not None:
                    if (pos.side == "BUY" and curr_p <= pos.stop_loss) or (pos.side == "SELL" and curr_p >= pos.stop_loss):
                        _, net_pnl, msg = self.close_position(pid, exit_reason="STOP_LOSS_HIT")
                        closed_events.append(f"SL_HIT: {pos.symbol} ({msg})")
                        continue

                # Take Profit Trigger
                if pos.take_profit is not None:
                    if (pos.side == "BUY" and curr_p >= pos.take_profit) or (pos.side == "SELL" and curr_p <= pos.take_profit):
                        _, net_pnl, msg = self.close_position(pid, exit_reason="TAKE_PROFIT_HIT")
                        closed_events.append(f"TP_HIT: {pos.symbol} ({msg})")
                        continue

            self._save_positions()
            self._recalculate_account()
        return closed_events

    def _recalculate_account(self) -> None:
        """Update floating equity and margin levels from active positions."""
        tot_unrealized = sum(p.unrealized_pnl_acc for p in self.positions.values())
        tot_margin = sum(p.margin_used for p in self.positions.values())
        self.account.update_equity(tot_unrealized, tot_margin)
        self.account.save(state_path=getattr(self, "account_state_path", None))
