"""Trading Intelligence Platform - Operational CLI Backtest Runner.

Executes quantitative backtests over historical datasets and displays
institutional risk-adjusted performance metrics.
"""

import argparse
from pathlib import Path

import pandas as pd

from backtesting.engine import BacktestEngine
from data.historical.parquet_store import ParquetCandleStore


def load_backtest_data(
    symbol: str,
    timeframe: str,
    candles_count: int,
    data_csv: str | Path | None = None,
) -> tuple[pd.DataFrame, str]:
    """Load authentic user-supplied CSV or existing local Parquet history; never fabricate bars."""
    if data_csv is not None:
        source_path = Path(data_csv).expanduser()
        if not source_path.is_file():
            raise FileNotFoundError(f"Backtest CSV does not exist: {source_path}")
        frame = pd.read_csv(source_path)
        provenance = f"USER_SUPPLIED_CSV:{source_path}"
    else:
        frame = ParquetCandleStore().read_candles(symbol, timeframe)
        provenance = "LOCAL_PARQUET_STORE"
    if frame is None or frame.empty:
        raise ValueError("No historical candles available; provide --data-csv or populate the local Parquet store.")
    if candles_count < 20:
        raise ValueError("Backtest requires at least 20 candles.")
    frame.columns = [str(column).strip().lower() for column in frame.columns]
    frame = BacktestEngine._validated_candles(frame, minimum_rows=20).tail(candles_count)
    frame = BacktestEngine._validated_candles(frame, minimum_rows=20)
    return frame, provenance


def run_backtest_cli(
    symbol: str = "BTC-USD",
    candles_count: int = 150,
    initial_capital: float = 100000.0,
    timeframe: str = "1h",
    data_csv: str | Path | None = None,
) -> None:
    """Programmatic entry point for running backtests via CLI."""
    df, provenance = load_backtest_data(symbol, timeframe, candles_count, data_csv)
    print("\n========================================================")
    print("  EVENT-DRIVEN BACKTEST EXECUTION SUMMARY")
    print("========================================================")
    print(f"Symbol:           {symbol}")
    print(f"Bars Processed:   {len(df)}")
    print(f"Data Provenance:  {provenance}")
    print(f"Initial Capital:  ${initial_capital:,.2f}")
    print("========================================================\n")

    engine = BacktestEngine(initial_capital=initial_capital)
    result = engine.run(df, symbol=symbol, timeframe=timeframe)
    m = result["metrics"]
    costs = result.get("execution_cost_assumptions_bps", {})
    annualization = result.get("annualization_policy", {})

    print("---------------- PERFORMANCE REPORT ----------------")
    print(f"Execution Timing:              {result.get('execution_timing', 'unspecified')}")
    print(f"Entries Skipped After Gaps:    {result.get('skipped_gap_entries', 0)}")
    print(
        "Annualization:                 "
        f"{annualization.get('periods_per_year', 0):.2f} periods/year "
        f"({annualization.get('resolved_market', 'unknown')})"
    )
    print(f"Annualization Basis:           {annualization.get('assumption', 'unspecified')}")
    print(
        "Cost per market order (bps):   "
        f"spread={costs.get('half_spread_per_order', 0):.2f}, "
        f"slippage={costs.get('base_slippage_per_order', 0):.2f}, "
        f"fee={costs.get('taker_fee_per_order', 0):.2f}"
    )
    print(f"Total Cumulative Return:     {m.total_return_pct:+.2f}%")
    print(f"Sharpe Ratio:                 {m.sharpe_ratio:.2f}")
    print(f"Win Rate:                     {m.win_rate:.1f}%")
    print(f"Max Drawdown:                -{m.max_drawdown_pct:.2f}%")
    print("----------------------------------------------------\n")


def main():
    parser = argparse.ArgumentParser(description="Run Trading Intelligence System Backtest")
    parser.add_argument("--symbol", type=str, default="NSE:TCS", help="Market symbol to backtest (e.g. NSE:TCS, BSE:RELIANCE, BTC-USD)")
    parser.add_argument("--timeframe", type=str, default="5m", help="Candle timeframe (e.g. 5m, 15m, 1h, 1d)")
    parser.add_argument("--capital", type=float, default=500000.0, help="Initial portfolio capital")
    parser.add_argument("--data-csv", type=str, help="User-supplied chronological OHLCV CSV; otherwise use existing local Parquet history")
    parser.add_argument("--walk-forward", action="store_true", help="Execute chronological walk-forward validation with embargo splits")
    parser.add_argument("--folds", type=int, default=4, help="Number of walk-forward folds (default: 4)")
    args = parser.parse_args()

    clean_sym = args.symbol.strip().upper()
    try:
        df, data_source_provenance = load_backtest_data(args.symbol, args.timeframe, 240, args.data_csv)
    except (FileNotFoundError, ValueError, OSError) as exc:
        parser.error(str(exc))

    print("\n========================================================")
    print("  TRADING INTELLIGENCE PLATFORM -- BACKTEST EXECUTION")
    print("========================================================")
    print(f"Symbol:           {args.symbol}")
    print(f"Timeframe:        {args.timeframe}")
    print(f"Bars Processed:   {len(df)}")
    print(f"Data Provenance:  {data_source_provenance}")
    print(f"Initial Capital:  INR {args.capital:,.2f}" if "NSE" in clean_sym or "BSE" in clean_sym else f"Initial Capital:  ${args.capital:,.2f}")
    if "timestamp" in df.columns and len(df) > 0:
        print(f"Date Range:       {df['timestamp'].iloc[0]} to {df['timestamp'].iloc[-1]}")
    print("========================================================\n")

    if args.walk_forward:
        from backtesting.walk_forward import WalkForwardValidator
        print("Executing Chronological Walk-Forward Validation (Purged Embargo Splits)...")
        wfv = WalkForwardValidator(n_splits=min(args.folds, max(2, len(df) // 40)), train_ratio=0.60, embargo_bars=3)
        res = wfv.run_walk_forward(df, symbol=args.symbol, timeframe=args.timeframe)
        m = res["oos_metrics"]
        costs = res.get("execution_cost_assumptions_bps", {})
        annualization = res.get("annualization_policy", {})
        print("\n---------------- WALK-FORWARD OOS PERFORMANCE REPORT ----------------")
        print(f"Execution Timing:              {res.get('execution_timing', 'unspecified')}")
        print(f"Entries Skipped After Gaps:    {res.get('skipped_gap_entries', 0)}")
        print(
            "Annualization:                 "
            f"{annualization.get('periods_per_year', 0):.2f} periods/year "
            f"({annualization.get('resolved_market', 'unknown')})"
        )
        print(f"Annualization Basis:           {annualization.get('assumption', 'unspecified')}")
        print(
            "Cost per market order (bps):   "
            f"spread={costs.get('half_spread_per_order', 0):.2f}, "
            f"slippage={costs.get('base_slippage_per_order', 0):.2f}, "
            f"fee={costs.get('taker_fee_per_order', 0):.2f}"
        )
        print(f"Walk-Forward Folds:           {res.get('n_folds', 0)}")
        print(f"OOS Cumulative Return:        {m.total_return_pct:+.2f}%")
        print(f"OOS Sharpe Ratio:             {m.sharpe_ratio:.2f}")
        print(f"OOS Max Drawdown:            -{m.max_drawdown_pct:.2f}%")
        print(f"OOS Total Trades:             {m.total_trades}")
        print(f"OOS Win Rate:                 {m.win_rate:.1f}% ({m.winning_trades} wins / {m.losing_trades} losses)")
        print(f"OOS Profit Factor:            {m.profit_factor:.2f}")
        print("--------------------------------------------------------------------\n")
    else:
        engine = BacktestEngine(initial_capital=args.capital)
        result = engine.run(df, symbol=args.symbol, timeframe=args.timeframe)
        m = result["metrics"]
        costs = result.get("execution_cost_assumptions_bps", {})
        annualization = result.get("annualization_policy", {})

        print("---------------- PERFORMANCE REPORT ----------------")
        print(f"Execution Timing:              {result.get('execution_timing', 'unspecified')}")
        print(f"Entries Skipped After Gaps:    {result.get('skipped_gap_entries', 0)}")
        print(
            "Annualization:                 "
            f"{annualization.get('periods_per_year', 0):.2f} periods/year "
            f"({annualization.get('resolved_market', 'unknown')})"
        )
        print(f"Annualization Basis:           {annualization.get('assumption', 'unspecified')}")
        print(
            "Cost per market order (bps):   "
            f"spread={costs.get('half_spread_per_order', 0):.2f}, "
            f"slippage={costs.get('base_slippage_per_order', 0):.2f}, "
            f"fee={costs.get('taker_fee_per_order', 0):.2f}"
        )
        print(f"Total Cumulative Return:     {m.total_return_pct:+.2f}%")
        print(f"Annualized Return (CAGR):     {m.annualized_return_pct:+.2f}%")
        print(f"Sharpe Ratio:                 {m.sharpe_ratio:.2f}")
        print(f"Sortino Ratio:                {m.sortino_ratio:.2f}")
        print(f"Calmar Ratio:                 {m.calmar_ratio:.2f}")
        print(f"Max Drawdown:                -{m.max_drawdown_pct:.2f}% ({m.max_drawdown_bars} bars)")
        print(f"Total Executed Trades:        {m.total_trades}")
        print(f"Win Rate:                     {m.win_rate:.1f}% ({m.winning_trades} wins / {m.losing_trades} losses)")
        print(f"Profit Factor:                {m.profit_factor:.2f}")
        print(f"Payoff Ratio:                 {m.payoff_ratio:.2f}")
        print(f"Expected Return per Trade:   ${m.expectancy_dollars:+,.2f}")
        print(f"Market Exposure Time:         {m.exposure_time_pct:.1f}%")
        print("----------------------------------------------------\n")


if __name__ == "__main__":
    main()
