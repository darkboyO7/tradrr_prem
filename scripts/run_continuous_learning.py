"""Trading Intelligence Platform - Continuous Learning & Governance Runner.

Automates the background monitoring, chronological retraining, out-of-sample
governance validation, and model promotion cycle.
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from core.logging import get_logger, setup_logging
from learning.loop import ContinuousLearningCoordinator
from models.ml_classifier import LightGBMPredictor

logger = get_logger("learning_runner")


def load_historical_market_data(csv_path: str | Path, minimum_rows: int = 100) -> pd.DataFrame:
    """Load and validate a user-supplied chronological OHLCV dataset without fetching data."""
    source_path = Path(csv_path).expanduser()
    if not source_path.is_file():
        raise FileNotFoundError(f"Historical OHLCV CSV does not exist: {source_path}")
    frame = pd.read_csv(source_path)
    frame.columns = [str(column).strip().lower() for column in frame.columns]
    if frame.columns.has_duplicates:
        raise ValueError("Historical OHLCV CSV cannot contain duplicate column names.")
    required = ("timestamp", "open", "high", "low", "close", "volume")
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError(f"Historical OHLCV CSV is missing required columns: {', '.join(missing)}")
    if len(frame) < minimum_rows:
        raise ValueError(f"Historical OHLCV CSV requires at least {minimum_rows} rows.")

    timestamps = pd.to_datetime(frame["timestamp"], utc=True, errors="coerce")
    if timestamps.isna().any() or not timestamps.is_monotonic_increasing or timestamps.has_duplicates:
        raise ValueError("Historical timestamps must be valid, unique, and strictly increasing.")
    frame["timestamp"] = timestamps
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
        if not np.isfinite(frame[column].to_numpy(dtype=float)).all():
            raise ValueError(f"Historical OHLCV column '{column}' contains non-finite values.")
    if (frame[["open", "high", "low", "close"]] <= 0.0).any().any():
        raise ValueError("Historical OHLC prices must be positive.")
    if (frame["volume"] < 0.0).any():
        raise ValueError("Historical volume cannot be negative.")
    if (
        (frame["high"] < frame["low"]).any()
        or ((frame["open"] < frame["low"]) | (frame["open"] > frame["high"])).any()
        or ((frame["close"] < frame["low"]) | (frame["close"] > frame["high"])).any()
    ):
        raise ValueError("Historical OHLC values contain invalid candle ranges.")
    return frame


def main() -> None:
    parser = argparse.ArgumentParser(description="Trading Intelligence Platform - Gated Learning Research Runner")
    parser.add_argument("--symbol", type=str, default="BTC-USD", help="Target symbol")
    parser.add_argument("--data-csv", type=Path, help="User-supplied chronological OHLCV CSV")
    parser.add_argument("--enable-learning", action="store_true", help="Explicitly allow a learning cycle")
    parser.add_argument("--candles", type=int, default=300, help="Maximum trailing historical candles to analyze")
    parser.add_argument("--force", action="store_true", help="Force model retraining regardless of degradation status")
    args = parser.parse_args()

    setup_logging(level="INFO")
    if not args.enable_learning:
        print("Continuous learning is disabled. Pass --enable-learning and --data-csv to opt in.")
        return
    if args.data_csv is None:
        parser.error("--data-csv is required when --enable-learning is supplied.")
    if args.candles < 100:
        parser.error("--candles must be at least 100 for chronological training and OOS evaluation.")

    logger.info("Initializing Autonomous Continuous Learning Cycle...", symbol=args.symbol, candles=args.candles)

    # Only authentic, user-supplied historical data is accepted; no synthetic fallback.
    df = load_historical_market_data(args.data_csv).tail(args.candles).reset_index(drop=True)

    # 2. Coordinator
    coordinator = ContinuousLearningCoordinator()

    # 3. Setup baseline production model
    initial_prod_model = LightGBMPredictor(
        model_id="prod_baseline_v1",
        version="v1.0.0",
        n_estimators=30,
        learning_rate=0.05,
    )
    coordinator.set_production_model(initial_prod_model)

    # 4. Execute Governance Cycle
    result = coordinator.execute_governance_cycle(
        historical_candles_df=df,
        force_retrain=args.force,
    )

    print("\n" + "=" * 65)
    print("           CONTINUOUS LEARNING & GOVERNANCE SUMMARY           ")
    print("=" * 65)
    print(f"Triggered:              {result.triggered}")
    print(f"Trigger Reason:         {result.trigger_reason}")
    print(f"Active Model ID:        {result.active_model_id}")
    print(f"Candidate Model ID:     {result.candidate_model_id}")
    print(f"Promoted to Production: {result.promoted_to_production}")

    if result.promotion_verdict:
        v = result.promotion_verdict
        print("-" * 65)
        print(f"Promotion Verdict:      {v.get('status')}")
        print(f"Verdict Rationale:      {v.get('reason')}")
        cand_m = v.get("candidate_metrics", {})
        print(f"OOS Sharpe Ratio:       {cand_m.get('sharpe', 0.0):.2f}")
        print(f"OOS Win Rate:           {cand_m.get('win_rate', 0.0):.1f}%")
        print(f"OOS Max Drawdown:       {cand_m.get('max_drawdown', 0.0):.1f}%")
        print(f"OOS Profit Factor:      {cand_m.get('profit_factor', 0.0):.2f}")
    print("=" * 65 + "\n")


if __name__ == "__main__":
    main()
