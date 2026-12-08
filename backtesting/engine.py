"""Trading Intelligence Platform - Chronological Event-Driven Backtesting Engine.

Simulates trading strategies across historical market data with realistic fee deductions,
slippage models, dynamic position sizing, and stop-loss / take-profit order execution.
"""

from typing import Any

import numpy as np
import pandas as pd

from analysis.regime import MarketRegimeDetector
from backtesting.metrics import PerformanceMetricsCalculator
from core.instrument import MarketType
from core.symbol_resolver import SymbolResolver
from data.candle.resampler import parse_timeframe_to_minutes
from models.base import SignalAction
from paper_trading.models import OrderSide, PaperOrder, PaperPosition
from paper_trading.simulator import ExecutionSimulator
from risk.engine import RiskDecisionStatus, RiskEngine
from risk.limits import RiskLimits
from signals.fusion import SignalFusionEngine
from signals.technical import TechnicalSignalGenerator


class BacktestEngine:
    """Historical trading simulation coordinator."""

    @staticmethod
    def _validated_candles(df: pd.DataFrame, minimum_rows: int) -> pd.DataFrame:
        """Return a validated copy of chronological OHLCV data for offline simulation."""
        if not isinstance(df, pd.DataFrame) or df.empty or len(df) < minimum_rows:
            raise ValueError(f"Dataset has insufficient bars for backtesting (minimum {minimum_rows} required).")
        if df.columns.has_duplicates:
            raise ValueError("Backtest candle columns must have unique names.")

        required = ("open", "high", "low", "close", "volume")
        missing = [column for column in required if column not in df.columns]
        if missing:
            raise ValueError(f"Backtest candles are missing required columns: {', '.join(missing)}")

        candles = df.copy()
        for column in required:
            candles[column] = pd.to_numeric(candles[column], errors="coerce")
            values = candles[column].to_numpy(dtype=float)
            if not np.isfinite(values).all():
                raise ValueError(f"Backtest candle column '{column}' contains non-finite values.")

        if (candles[["open", "high", "low", "close"]] <= 0.0).any().any():
            raise ValueError("Backtest OHLC prices must all be positive.")
        if (candles["volume"] < 0.0).any():
            raise ValueError("Backtest volume cannot be negative.")
        if (candles["high"] < candles["low"]).any():
            raise ValueError("Backtest candle high cannot be below its low.")
        if ((candles["open"] < candles["low"]) | (candles["open"] > candles["high"])).any():
            raise ValueError("Backtest candle open must be within its low/high range.")
        if ((candles["close"] < candles["low"]) | (candles["close"] > candles["high"])).any():
            raise ValueError("Backtest candle close must be within its low/high range.")

        if "timestamp" in candles.columns:
            timestamps = pd.to_datetime(candles["timestamp"], utc=True, errors="coerce")
            if timestamps.isna().any():
                raise ValueError("Backtest timestamps must all be valid.")
            ts_idx = pd.DatetimeIndex(timestamps)
            if not ts_idx.is_monotonic_increasing or ts_idx.has_duplicates:
                raise ValueError("Backtest timestamps must be strictly increasing with no duplicates.")
            candles["timestamp"] = timestamps
        elif isinstance(candles.index, pd.DatetimeIndex):
            timestamps = pd.to_datetime(candles.index, utc=True, errors="coerce")
            if timestamps.isna().any():
                raise ValueError("Backtest index timestamps must all be valid.")
            if not timestamps.is_monotonic_increasing or timestamps.has_duplicates:
                raise ValueError("Backtest timestamps must be strictly increasing with no duplicates.")
            candles.index = timestamps
        elif not candles.index.is_monotonic_increasing or candles.index.has_duplicates:
            raise ValueError("Backtest row index must be strictly increasing with no duplicates.")
        return candles

    @staticmethod
    def annualization_policy(symbol: str, timeframe: str) -> dict[str, Any]:
        """Return explicit annualization assumptions for the instrument market and bar size."""
        timeframe_key = timeframe.strip().lower()
        bar_minutes = parse_timeframe_to_minutes(timeframe_key)
        instrument = SymbolResolver.resolve(symbol)
        market = instrument.market if instrument is not None else None
        if market is None and ":" in symbol:
            market_name = symbol.split(":", 1)[0].strip().upper()
            try:
                market = MarketType(market_name)
            except ValueError:
                market = None

        if market in (MarketType.NSE, MarketType.BSE):
            annual_sessions = 252.0
            if timeframe_key == "1w":
                periods = 52.0
            elif bar_minutes >= 1440:
                periods = annual_sessions * (1440.0 / bar_minutes)
            else:
                periods = annual_sessions * (375.0 / bar_minutes)
            assumption = "NSE/BSE: 252 sessions per year, 375 trading minutes per session"
        elif market == MarketType.FOREX:
            if timeframe_key == "1d":
                periods = 252.0
            elif timeframe_key == "1w":
                periods = 52.0
            else:
                periods = 252.0 * (1440.0 / bar_minutes)
            assumption = "Forex: 252 trading days per year, 24 hours per trading day"
        elif market in (MarketType.CRYPTO, MarketType.QUOTEX):
            if timeframe_key == "1d":
                periods = 365.0
            elif timeframe_key == "1w":
                periods = 365.0 / 7.0
            else:
                periods = 365.0 * (1440.0 / bar_minutes)
            assumption = "Crypto/underlying proxy: 365 calendar days per year, 24 hours per day"
        else:
            periods = 252.0 * (1440.0 / bar_minutes)
            assumption = "Unresolved market fallback: 252 days per year, 24 hours per day"

        return {
            "periods_per_year": periods,
            "assumption": assumption,
            "resolved_market": market.value if market is not None else "UNRESOLVED",
        }

    def __init__(
        self,
        initial_capital: float = 100000.0,
        limits: RiskLimits | None = None,
        simulator: ExecutionSimulator | None = None,
    ) -> None:
        if not np.isfinite(initial_capital) or initial_capital <= 0.0:
            raise ValueError("Backtest initial capital must be finite and positive.")
        self.initial_capital = initial_capital
        self.limits = limits or RiskLimits()
        self.simulator = simulator or ExecutionSimulator()

    def run(
        self,
        df: pd.DataFrame,
        symbol: str = "BTC-USD",
        timeframe: str = "1h",
        ml_model: Any | None = None,
        simulation_start_index: int = 0,
    ) -> dict[str, Any]:
        """Execute a full chronological backtest over an OHLCV dataset.

        Rows before ``simulation_start_index`` are feature warm-up context only and
        cannot create positions or appear in the returned equity curve.

        Returns:
            Dictionary containing:
                - 'equity_curve': pd.Series
                - 'trades': List of completed trades
                - 'metrics': PerformanceReport
        """
        df = self._validated_candles(df, minimum_rows=20)
        if not isinstance(simulation_start_index, int) or not 0 <= simulation_start_index < len(df):
            raise ValueError("simulation_start_index must identify a candle within the validated dataset.")

        # Initialize engines
        regime_detector = MarketRegimeDetector()
        tech_generator = TechnicalSignalGenerator()
        fusion_engine = SignalFusionEngine()
        risk_engine = RiskEngine(initial_capital=self.initial_capital, limits=self.limits)

        # Precompute features and regimes
        classified_df = regime_detector.classify_dataframe(df)
        vol_map = {"COMPRESSED": 0.0, "NORMAL": 1.0, "ELEVATED": 2.0, "EXTREME": 3.0}
        if "volatility_regime" in classified_df.columns:
            classified_df_ml = classified_df.copy()
            classified_df_ml["volatility_regime"] = classified_df_ml["volatility_regime"].map(
                lambda v: vol_map.get(str(v), 1.0)
            )
        else:
            classified_df_ml = classified_df

        ml_preds_by_idx: dict[Any, Any] = {}
        if ml_model is None:
            ml_prediction_status = "NOT_PROVIDED"
        elif not getattr(ml_model, "is_fitted", False):
            ml_prediction_status = "NOT_FITTED"
        else:
            try:
                preds_list = list(ml_model.predict(classified_df_ml))
            except Exception as exc:
                raise ValueError("ML prediction failed; refusing to continue as a rules-only backtest.") from exc
            if len(preds_list) != len(classified_df.index):
                raise ValueError("ML prediction count does not match the backtest candle count.")
            ml_preds_by_idx = dict(zip(classified_df.index, preds_list))
            ml_prediction_status = "USED"

        cash = self.initial_capital
        equity_records = []
        completed_trades: list[dict[str, Any]] = []
        active_position: PaperPosition | None = None
        active_entry_fee = 0.0
        active_entry_bar = -1
        pending_decision = None
        skipped_gap_entries = 0

        def settle_active_position(
            market_price: float,
            exit_reason: str,
            exit_index: Any,
            exit_bar_position: int,
        ) -> dict[str, Any] | None:
            nonlocal cash, active_position, active_entry_fee, active_entry_bar
            if active_position is None:
                return None
            exit_order = PaperOrder(
                order_id=f"exit_{exit_bar_position}",
                symbol=symbol,
                side=OrderSide.SELL if active_position.side == OrderSide.BUY else OrderSide.BUY,
                quantity=active_position.quantity,
            )
            fill_price, exit_fee, _ = self.simulator.simulate_fill(exit_order, market_price)
            cash -= exit_fee
            if active_position.side == OrderSide.BUY:
                gross_pnl = (fill_price - active_position.entry_price) * active_position.quantity
            else:
                gross_pnl = (active_position.entry_price - fill_price) * active_position.quantity
            cash += gross_pnl
            net_pnl = gross_pnl - active_entry_fee - exit_fee
            entry_notional = active_position.entry_price * active_position.quantity
            trade = {
                "symbol": symbol,
                "side": active_position.side.value,
                "entry_price": active_position.entry_price,
                "exit_price": fill_price,
                "quantity": active_position.quantity,
                "gross_pnl": round(gross_pnl, 2),
                "entry_fee": round(active_entry_fee, 2),
                "exit_fee": round(exit_fee, 2),
                "pnl": round(net_pnl, 2),
                "return_pct": round((net_pnl / entry_notional) * 100.0, 3) if entry_notional > 0 else 0.0,
                "reason": exit_reason,
                "entry_bar": active_position.opened_at,
                "exit_bar": exit_index,
                "duration_bars": max(1, exit_bar_position - active_entry_bar),
            }
            active_position = None
            active_entry_fee = 0.0
            active_entry_bar = -1
            return trade

        for bar_position, (idx, row) in enumerate(classified_df.iterrows()):
            if bar_position < simulation_start_index:
                continue
            current_price = float(row["close"])
            high_price = float(row["high"])
            low_price = float(row["low"])
            open_price = float(row["open"])
            atr = float(row.get("atr_14", current_price * 0.01))

            # A decision uses the prior candle close and can only enter at this candle's open.
            if pending_decision is not None:
                original = pending_decision
                gap_invalidated = (
                    original.action == SignalAction.BUY
                    and not original.stop_loss < open_price < original.take_profit
                ) or (
                    original.action == SignalAction.SELL
                    and not original.take_profit < open_price < original.stop_loss
                )
                if gap_invalidated:
                    skipped_gap_entries += 1
                else:
                    shift = open_price - original.entry_price
                    entry_decision = original.model_copy(update={
                        "entry_price": open_price,
                        "stop_loss": original.stop_loss + shift,
                        "take_profit": original.take_profit + shift,
                    })
                    risk_engine.update_portfolio_state(cash, {})
                    risk_decision = risk_engine.evaluate_trade(entry_decision)
                    if risk_decision.status in (RiskDecisionStatus.APPROVED, RiskDecisionStatus.RESIZED):
                        side = OrderSide.BUY if entry_decision.action == SignalAction.BUY else OrderSide.SELL
                        entry_order = PaperOrder(
                            order_id=f"entry_{bar_position}",
                            symbol=symbol,
                            side=side,
                            quantity=risk_decision.approved_quantity,
                            stop_loss=risk_decision.stop_loss,
                            take_profit=risk_decision.take_profit,
                        )
                        estimated_fill_price, _, _ = self.simulator.simulate_fill(entry_order, open_price)
                        if side == OrderSide.BUY:
                            actual_risk = estimated_fill_price - entry_decision.stop_loss
                            actual_reward = entry_decision.take_profit - estimated_fill_price
                        else:
                            actual_risk = entry_decision.stop_loss - estimated_fill_price
                            actual_reward = estimated_fill_price - entry_decision.take_profit
                        filled_risk_decision = None
                        if actual_risk > 0 and actual_reward > 0:
                            filled_entry_decision = entry_decision.model_copy(update={
                                "entry_price": estimated_fill_price,
                                "risk_reward_ratio": actual_reward / actual_risk,
                            })
                            filled_risk_decision = risk_engine.evaluate_trade(
                                filled_entry_decision,
                                requested_quantity=risk_decision.approved_quantity,
                            )
                        if filled_risk_decision is not None and filled_risk_decision.status in (
                            RiskDecisionStatus.APPROVED,
                            RiskDecisionStatus.RESIZED,
                        ):
                            entry_order.quantity = filled_risk_decision.approved_quantity
                            fill_price, fee, _ = self.simulator.simulate_fill(entry_order, open_price)
                            fill_inside_risk_range = (
                                filled_risk_decision.stop_loss < fill_price < filled_risk_decision.take_profit
                                if side == OrderSide.BUY
                                else filled_risk_decision.take_profit < fill_price < filled_risk_decision.stop_loss
                            )
                            if fill_inside_risk_range and filled_risk_decision.approved_quantity > 0:
                                cash -= fee
                                active_entry_fee = fee
                                active_entry_bar = bar_position
                                active_position = PaperPosition(
                                    position_id=f"pos_{bar_position}",
                                    symbol=symbol,
                                    side=side,
                                    quantity=filled_risk_decision.approved_quantity,
                                    entry_price=fill_price,
                                    current_price=fill_price,
                                    stop_loss=filled_risk_decision.stop_loss,
                                    take_profit=filled_risk_decision.take_profit,
                                )
                                active_position.opened_at = idx
                pending_decision = None

            # Manage positions against this candle, including a position entered at its open.
            if active_position is not None:
                active_position.update_price(current_price)

                exit_price: float | None = None
                exit_reason = ""

                if active_position.side == OrderSide.BUY:
                    if low_price <= active_position.stop_loss:
                        exit_price = min(open_price, active_position.stop_loss)
                        exit_reason = "STOP_LOSS_HIT"
                    elif high_price >= active_position.take_profit:
                        exit_price = active_position.take_profit
                        exit_reason = "TAKE_PROFIT_HIT"
                elif active_position.side == OrderSide.SELL:
                    if high_price >= active_position.stop_loss:
                        exit_price = max(open_price, active_position.stop_loss)
                        exit_reason = "STOP_LOSS_HIT"
                    elif low_price <= active_position.take_profit:
                        exit_price = active_position.take_profit
                        exit_reason = "TAKE_PROFIT_HIT"

                if exit_price is not None:
                    trade = settle_active_position(exit_price, exit_reason, idx, bar_position)
                    if trade is not None:
                        completed_trades.append(trade)

            # Mark the current close, then create a decision for the next candle's open.
            current_equity = cash + (active_position.unrealized_pnl if active_position else 0.0)
            open_pos_map = {symbol: active_position.quantity * current_price} if active_position else {}
            risk_engine.update_portfolio_state(current_equity, open_pos_map)

            if active_position is None and bar_position < len(classified_df) - 1:
                regime_state = regime_detector.classify_bar(row)
                tech_signals = tech_generator.evaluate_bar(row)
                decision = fusion_engine.fuse(
                    symbol=symbol,
                    current_price=current_price,
                    atr=atr,
                    regime=regime_state,
                    technical_signals=tech_signals,
                    ml_prediction=ml_preds_by_idx.get(idx),
                )

                if decision.action in (SignalAction.BUY, SignalAction.SELL):
                    pending_decision = decision

            if bar_position == len(classified_df) - 1 and active_position is not None:
                trade = settle_active_position(current_price, "END_OF_DATA", idx, bar_position)
                if trade is not None:
                    completed_trades.append(trade)

            # Record periodic equity
            unrealized = active_position.unrealized_pnl if active_position else 0.0
            equity_records.append(cash + unrealized)

        # Build equity curve Series
        ts_index = df["timestamp"] if "timestamp" in df.columns else df.index
        equity_curve = pd.Series(
            equity_records,
            index=ts_index.iloc[simulation_start_index:] if isinstance(ts_index, pd.Series) else ts_index[simulation_start_index:],
            name="equity",
        )

        # Calculate metrics
        annualization = self.annualization_policy(symbol, timeframe)
        periods_year = annualization["periods_per_year"]
        metrics = PerformanceMetricsCalculator.calculate_metrics(
            equity_curve=equity_curve,
            trades=completed_trades,
            periods_per_year=periods_year,
            initial_equity=self.initial_capital,
        )

        return {
            "equity_curve": equity_curve,
            "trades": completed_trades,
            "metrics": metrics,
            "execution_timing": "signal_at_close_fill_at_next_open",
            "ml_prediction_status": ml_prediction_status,
            "simulation_start_index": simulation_start_index,
            "skipped_gap_entries": skipped_gap_entries,
            "annualization_policy": annualization,
            "execution_cost_assumptions_bps": {
                "half_spread_per_order": float(self.simulator.half_spread_bps),
                "base_slippage_per_order": float(self.simulator.slippage_base_bps),
                "taker_fee_per_order": float(self.simulator.taker_fee_pct) * 10000.0,
            },
        }

    def run_binary_options(
        self,
        df: pd.DataFrame,
        symbol: str = "QUOTEX:BTCUSD_QX",
        timeframe: str = "5m",
        expiry_bars: int = 3,
        payout_pct: float = 0.85,
        stake_amount: float = 100.0,
        ml_model: Any | None = None,
    ) -> dict[str, Any]:
        """Execute chronological binary options backtest adhering to Quotex payout & settlement rules.
        
        Rules:
        - Signal evaluated at bar t close.
        - Entry executes at bar t+1 open (zero lookahead).
        - Settlement occurs at bar t+1+expiry_bars close.
        - Win payout = +stake * payout_pct.
        - Loss = -stake.
        - Tie (price equal to strike) = 0.0 (stake returned).
        - Break-even win rate is 1 / (1 + payout_pct) = ~54.05% for payout=0.85.
        - Equity records the outcome at expiry close; there is no intratrade contract valuation.
        """
        if not isinstance(expiry_bars, int) or expiry_bars < 1:
            raise ValueError("Binary backtest expiry_bars must be a positive integer.")
        try:
            payout_pct = float(payout_pct)
            stake_amount = float(stake_amount)
        except (TypeError, ValueError) as exc:
            raise ValueError("Binary backtest payout_pct and stake_amount must be numeric.") from exc
        if not np.isfinite(payout_pct) or not 0.20 <= payout_pct <= 1.00:
            raise ValueError("Binary backtest payout_pct must be between 0.20 and 1.00.")
        if not np.isfinite(stake_amount) or stake_amount <= 0.0:
            raise ValueError("Binary backtest stake_amount must be finite and positive.")
        if stake_amount > self.initial_capital:
            raise ValueError("Binary backtest stake_amount cannot exceed initial capital.")
        df = self._validated_candles(df, minimum_rows=20 + expiry_bars)

        regime_detector = MarketRegimeDetector()
        tech_generator = TechnicalSignalGenerator()
        fusion_engine = SignalFusionEngine()

        classified_df = regime_detector.classify_dataframe(df)
        cash = self.initial_capital
        equity_records = []
        completed_trades: list[dict[str, Any]] = []
        skipped_insufficient_capital_entries = 0
        if ml_model is None:
            ml_prediction_status = "NOT_PROVIDED"
        elif not getattr(ml_model, "is_fitted", False):
            ml_prediction_status = "NOT_FITTED"
        else:
            ml_prediction_status = "USED"

        n_rows = len(classified_df)
        i = 0
        while i < n_rows - expiry_bars - 1:
            row = classified_df.iloc[i]
            current_price = float(row["close"])
            atr = float(row.get("atr_14", current_price * 0.01))

            regime_state = regime_detector.classify_bar(row)
            tech_signals = tech_generator.evaluate_bar(row)

            ml_pred = None
            if ml_prediction_status == "USED":
                try:
                    p_list = list(ml_model.predict(classified_df.iloc[[i]]))
                except Exception as exc:
                    raise ValueError("ML prediction failed; refusing to continue as a rules-only backtest.") from exc
                if len(p_list) != 1:
                    raise ValueError("ML prediction count must equal one for the current binary-options candle.")
                ml_pred = p_list[0]

            decision = fusion_engine.fuse(
                symbol=symbol,
                current_price=current_price,
                atr=atr,
                regime=regime_state,
                technical_signals=tech_signals,
                ml_prediction=ml_pred,
            )

            # Record current equity before possible trade
            equity_records.append(cash)

            # Check if decision clears hurdle
            if decision.action in (SignalAction.BUY, SignalAction.SELL):
                if cash < stake_amount:
                    skipped_insufficient_capital_entries += 1
                    i += 1
                    continue
                # Entry at t+1 open
                entry_row = classified_df.iloc[i + 1]
                entry_price = float(entry_row["open"])

                # Expiry settlement at t + 1 + expiry_bars close
                exit_idx = i + 1 + expiry_bars
                exit_row = classified_df.iloc[exit_idx]
                exit_price = float(exit_row["close"])

                # Evaluate win / loss / tie
                if decision.action == SignalAction.BUY:
                    if exit_price > entry_price:
                        pnl = stake_amount * payout_pct
                        outcome = "WIN"
                    elif exit_price < entry_price:
                        pnl = -stake_amount
                        outcome = "LOSS"
                    else:
                        pnl = 0.0
                        outcome = "TIE"
                else:  # SELL / PUT
                    if exit_price < entry_price:
                        pnl = stake_amount * payout_pct
                        outcome = "WIN"
                    elif exit_price > entry_price:
                        pnl = -stake_amount
                        outcome = "LOSS"
                    else:
                        pnl = 0.0
                        outcome = "TIE"

                # Keep account equity at the pre-settlement balance during the contract.
                for _ in range(expiry_bars):
                    equity_records.append(cash)
                cash += pnl
                completed_trades.append({
                    "symbol": symbol,
                    "action": decision.action.value,
                    "entry_price": entry_price,
                    "exit_price": exit_price,
                    "stake": stake_amount,
                    "pnl": round(pnl, 2),
                    "return_pct": round((pnl / stake_amount) * 100.0, 2),
                    "outcome": outcome,
                    "payout_pct": payout_pct,
                    "entry_bar": i + 1,
                    "exit_bar": exit_idx,
                    "duration_bars": expiry_bars,
                })
                # Realize the outcome at the expiry close, then resume on the next bar.
                equity_records.append(cash)
                i = exit_idx + 1
            else:
                i += 1

        # Pad remaining bars
        while len(equity_records) < len(classified_df):
            equity_records.append(cash)

        ts_index = df["timestamp"] if "timestamp" in df.columns else df.index
        curve_index = ts_index.iloc[:len(classified_df)] if isinstance(ts_index, pd.Series) else ts_index[:len(classified_df)]
        equity_curve = pd.Series(equity_records[:len(classified_df)], index=curve_index, name="equity")

        annualization = self.annualization_policy(symbol, timeframe)
        periods_year = annualization["periods_per_year"]
        metrics = PerformanceMetricsCalculator.calculate_metrics(
            equity_curve=equity_curve,
            trades=completed_trades,
            periods_per_year=periods_year,
            initial_equity=self.initial_capital,
        )

        return {
            "equity_curve": equity_curve,
            "trades": completed_trades,
            "metrics": metrics,
            "break_even_win_rate_pct": round(1.0 / (1.0 + payout_pct) * 100.0, 2),
            "annualization_policy": annualization,
            "equity_marking": "flat_until_expiry_outcome_realized_no_intratrade_mark",
            "ml_prediction_status": ml_prediction_status,
            "skipped_insufficient_capital_entries": skipped_insufficient_capital_entries,
        }
