# Trading Intelligence Platform Development Plan

**Project:** `D:\ant`  
**Scope:** Analysis and research readiness; no order execution  
**Updated:** 2026-11-01

## Operating boundaries

- Preserve existing ledgers, model artifacts, policies, reports, and local working changes.
- Keep real-money execution disabled, and paper trading, background workers, outcome resolution, continuous learning, and automatic model promotion stopped.
- Do not access credentials or connect to brokers/exchanges for execution.
- Do not commit, push, merge, rebase, or reset Git history.
- Treat reported accuracy as unmet until valid prospective evidence satisfies the frozen governance policy.

## Development phases

### 1. Fail-closed analysis inputs — complete

- Reject non-finite or non-positive price/ATR inputs before signal scoring or risk-envelope calculations.
- Show normalized fusion outputs as uncalibrated score shares unless empirical calibration is established.
- Reject malformed labels, probability matrices, or forward returns before calculating evaluation metrics.

### 2. Decision and evaluation consistency — complete (source review; runtime verification pending)

- Review API, dashboard, and persisted prediction-contract consumers for labels that imply unsupported calibration or accuracy.
- Keep compatibility fields stable while making the displayed meaning explicit.
- Verify that invalid inputs always produce a non-accepted evaluation state and a no-trade analysis result.
- Clarify signal-strength semantics across the web dashboard, scanner, desktop dashboard, and Quotex analysis banner without renaming compatibility fields.

### 3. Offline research improvements — in progress, gated by evidence

- Use existing, permitted historical datasets for chronological, horizon-aware research only.
- Keep experiments separate from protected model artifacts and frozen policy thresholds.
- Report coverage, calibration, transaction friction, confidence intervals, and regime breakdowns; do not tune on the final holdout.
- Do not claim a target is met based on retrospective results alone.
- Validate OHLCV values and timestamp ordering before simulation so malformed bars cannot produce performance claims.
- Keep offline backtests data-only: accept a supplied chronological OHLCV CSV or existing local Parquet history, with no live-feed fetch, synthetic fallback, or missing-value filling.

### 4. Operational readiness — authorization and evidence required

- Official broker-feed integration requires an approved provider and user-managed credentials.
- The 60-day / 100-observation prospective milestone requires explicit authorization to start a paper-observation workflow.
- Model promotion remains disabled unless all frozen governance gates and required human approvals are met.
- API startup must not launch background outcome resolution, and live ingestion or provider-fetch paths remain off unless explicitly enabled in configuration or at the command entry point.

## Work completed in this pass

- Added invalid price/ATR handling to return `NO_TRADE` before signal and risk calculations.
- Labeled fusion outputs as uncalibrated score shares in the dashboard and decision schema.
- Relabeled web and desktop signal-strength displays while preserving the existing API fields and filter behavior.
- Added evaluator validation for label IDs, probability-matrix shape, finite/ranged values, row sums, and forward-return alignment; invalid inputs return `VALIDATION_FAILED`.
- Added a deterministic L=5 stationary block-bootstrap interval for out-of-sample accuracy and included it as supplementary report telemetry; the registered Wilson acceptance gate is unchanged.
- Sort multi-instrument evaluation rows by UTC timestamp, split on complete timestamps with a whole-timestamp embargo, and use timestamp-grouped folds/bootstrap resampling.
- Apply the frozen 6 bps Indian-equity cost assumption to report net trade win rate and expectancy with a stationary-bootstrap interval; report ADX regime splits and disclose that overlapping forecasts prevent portfolio drawdown/cumulative-return claims.
- Added a supplementary greedy cohort that removes overlapping forecast windows per instrument at the configured horizon and reports close-to-close net expectancy with a timestamp-block interval; it explicitly does not claim execution or portfolio metrics.
- Added fail-closed candle validation to both offline backtest entry points: required finite OHLCV, positive prices, valid candle ranges, nonnegative volume, and strictly increasing unique UTC timestamps when timestamps are provided (or row indexes otherwise). Binary-option replay also rejects invalid expiry, payout, or stake parameters.
- Corrected the OHLCV backtest to decide at candle close and enter at the next candle open, reject gap-invalidated entries, include the entry candle in stop/target checks, and close any remaining position at the final sample price. Trade P&L includes both entry and exit fees; portfolio metrics use the supplied initial capital as the baseline.
- Surface execution timing, skipped gap entries, and per-order spread/slippage/fee assumptions in backtest results and CLI output.
- Annualize Sharpe, Sortino, and CAGR using instrument-market trading hours and bar interval; expose the assumption and periods/year in results and CLI output.
- Preserve the complete pre-fold candle history for rolling-feature warm-up in chronological validation while excluding all pre-fold bars from trade generation and the OOS equity curve.
- Write each model evaluation into a new timestamped `reports/evaluations/` folder so running research cannot overwrite the legacy report or write into the model vault.
- Make training candidate IDs path-safe, use microsecond version IDs, and refuse an existing staging directory to prevent candidate artifact overwrites.
- Anchor training artifacts to the project root and disable persistent candle-cache writes in research-only NSE/BSE provider instances.
- Correct binary-option equity timing so payouts/losses appear at expiry rather than at the signal candle; disclose that contract values are not marked between entry and settlement.
- Reject binary-option payouts outside the documented 20–100% range and skip new contracts when available cash is below the stake.
- Reject negative, non-finite, or implausibly large simulator cost settings and invalid fill prices/quantities; combined spread and slippage cannot erase the reference price.
- Clarified that the existing backtest walk-forward helper replays a fixed rule-based strategy and does not train a model; its result now states this explicitly.
- Make requested, fitted ML inference fail the backtest on prediction errors or output-count mismatches instead of silently reverting to rules-only signals; expose whether ML was used, not supplied, or unfitted.
- Re-evaluate OHLCV backtest sizing and risk/reward at the adverse simulated entry fill, so spread and slippage cannot silently increase the planned stop risk or invalidate the required reward/risk ratio.
- Correct annualization for multi-day NSE/BSE candles and reject non-finite or malformed equity/trade inputs at the shared portfolio-metrics boundary.
- Add same-OOS training class-prior Brier/log-loss and fixed-threshold prior-bar persistence balanced-accuracy diagnostics without changing acceptance thresholds; explicitly leave ATR-adaptive persistence and overlapping-horizon portfolio return comparisons unavailable.
- Harden the prospective evaluator against missing prediction records/probabilities and prevent a "promotion ready" verdict while frozen-policy gates, a prediction-time prior comparison, timestamp-grouped cumulative-return uncertainty, or human sign-offs are missing.
- Increase persisted prospective probability precision to eight decimal places so the policy's 1e-5 normalization check can validate serialized rows without rounding drift.
- Align offline ECE bins with the frozen [1/3, 1] confidence range and report confidence-accuracy monotonicity only from bins with at least 10 observations; wire the same monotonicity gate into prospective readiness evaluation.
- Carry training-label class frequencies through candidate metadata into future prospective records and compare prediction-time priors against outcomes; records without a verified ex-ante baseline continue to fail the prior gates.
- Disable continuous-learning and paper-trading CLI entry points by default; require an explicit opt-in and validated user-supplied chronological OHLCV CSV, and remove synthetic candles from those operational paths.
- Keep backtests offline and reproducible: both CLI entry points use only a validated user CSV or already-stored local Parquet history; live exchange fetches, synthetic fallback bars, and forward/back filling are removed.
- Keep API live-data fetching, live ingestion, and background outcome resolution disabled by default; require explicit opt-in for the standalone live-ingestion and prospective paper-worker runners.
- Default-off API controls now block live ingestion/fetch, background learning, simulated order fills, model-cycle triggers, and snapshot restoration. Direct candidate training also requires an explicit `--enable-training` flag; automatic promotion remains disabled in the controller.
- Disabled retrospective auto-promotion in the shared `ModelGovernor` by default. Candidates that pass backtest quality gates are reported evaluation-only unless a caller explicitly constructs the governor with promotion enabled.
- Updated the desktop analysis banner to describe the displayed metric as an uncalibrated signal-strength score.

## Verification status

- Changed source sections were reviewed after editing.
- Tests and trading workflows were not run in this pass.
- Accuracy and prospective observation gates remain unmet; no model weights were changed.
