# Evaluation Method Review and Corrections

**Project:** `D:\ant`  
**Date:** 2026-11-01  
**Purpose:** Record methodological corrections without rewriting historical reports or model artifacts.

## Chronological holdout construction

The feature builder creates rows instrument by instrument. A row-count split over that concatenated table does not guarantee a common chronological cutoff across instruments. That can leave different time periods in train and out-of-sample partitions for different symbols.

The development path now attaches each row's instrument and UTC timestamp, sorts the combined observations by timestamp, and splits on distinct timestamps. Embargo bars are excluded as whole timestamps, so instruments sharing a candle close cannot be divided across train and OOS partitions. The accuracy evaluator receives train/OOS timestamp metadata for its chronology and overlap audit.

Walk-forward folds can use the same timestamp groups. They split on complete time steps, apply embargoes in time steps, and feed timestamp groups to the stationary bootstrap so contemporaneous instruments remain together during resampling.

## Return and cost labels

The evaluator's `fwd_returns` are calculated from future close prices and then signed by the predicted direction. They are gross directional returns. They do not deduct commission, statutory charges, spread, or slippage.

The research evaluator now computes a class-prior probability baseline from training labels only and evaluates its Brier score and log loss on the same OOS labels as the candidate. Reports also include candidate multiclass log loss and a prior-bar direction persistence balanced-accuracy comparison using the same fixed return threshold as the target. The persistence diagnostic is unavailable for ATR-adaptive labels, and the policy's portfolio net-return comparison remains uncomputed because the per-bar horizon labels overlap and do not encode an executable portfolio path. These are exploratory diagnostics, not a promotion verdict.

The prospective evaluator previously filled missing prediction probabilities with a fabricated near-uniform vector, estimated the class prior from the resolved labels being evaluated, and could emit `PROMOTION_READY` after checking only a subset of the frozen policy. It now withholds metrics when resolved outcomes cannot be reconciled to valid prediction records, marks required but unimplemented gates as failed, computes Brier and log-loss comparisons from a verified prediction-time class prior, and never claims automatic promotion. Candidate training metadata now carries training-label frequencies into future paper prediction records; older frozen artifacts without that metadata cannot pass the prior gates. Its per-observation bootstrap interval is labeled separately from the policy-required timestamp-grouped cumulative-return interval.

Calibration diagnostics now use ten confidence bins over [1/3, 1], matching `POL-GOV-2026-001`. Both offline and prospective reports check confidence-accuracy monotonicity across populated bins containing at least ten observations. Fewer than two such bins is reported as insufficient evidence; it does not pass the calibration gate.

The unified CLI's `learn` and `paper` commands, and their standalone runners, now return without starting when their explicit enable flags are absent. When opted in, both require a user-supplied chronological OHLCV CSV that passes finite-value, candle-range, and timestamp-order checks. The learning path no longer uses a forced retraining expression or synthetic market generator; neither command was run.

Existing `reports/model_evaluation.md` content is preserved as historical output. Its “Net Expectancy” labels are not supported by the input calculations and should be interpreted as gross expectancy before transaction costs. The report generator and training summaries now label gross values correctly and calculate net trade statistics using the frozen 6 bps Indian-equity assumption, including timestamp-grouped expectancy intervals and ADX regime splits.

Net cumulative portfolio return, Sharpe, and drawdown are not calculated from these overlapping per-bar forecast returns. Those portfolio-level gates remain unproven and require a non-overlapping execution/position-sizing simulation before they can be reported.

The evaluation runner now also reports a supplementary greedy cohort that selects at most one forecast per instrument per horizon window, applies the frozen cost assumption, and bootstraps expectancy by timestamp blocks. Its return inputs remain close-to-close labeled horizon returns; simultaneous instruments are pooled as observations, and there is no entry/exit fill or intrahorizon mark-to-market path. This supports a less-overlapped trade-expectancy diagnostic only; it does not establish portfolio return, Sharpe, or drawdown.

## Event-driven backtest input and walk-forward scope

Both event-driven backtest entry points now reject missing/non-finite OHLCV values, non-positive prices, impossible candle ranges, negative volume, invalid timestamps, and timestamps that are unsorted or duplicated (or row indexes that are unsorted or duplicated when dates are absent). The binary-options replay also validates its expiry, payout, and stake inputs. These checks run only when a caller explicitly invokes the offline simulation; no market data was fetched and no simulation was run during this change.

The OHLCV engine now calculates a signal from candle `t` and attempts entry at candle `t+1` open. A gap outside the signal's stop/target interval cancels the entry. Stop/target checks include the entry candle, stop gaps are filled at the worse of the open and stop, and remaining positions are closed at the final close. Completed trade P&L includes both entry and exit fees. Initial capital is included in equity return, drawdown, and bar-return calculations. Results expose the timing, skipped gap entries, and configured per-order cost components. The default simulator assumes 1.0 bps half-spread, 1.5 bps base slippage, and 6.0 bps taker fee per market order (approximately 17 bps across entry and exit); callers should configure costs for the intended market. This is separate from the 6 bps trade-statistics assumption in the Indian-equity classifier evaluator.

The shared execution simulator rejects negative/non-finite cost assumptions, spread or slippage settings above 10,000 bps per order, and fee rates above 100%. It also rejects invalid market prices and quantities, and requires a valid positive limit price for passive orders. This prevents malformed simulator settings from manufacturing favorable fills or non-finite results.

Annualization is market-aware: NSE/BSE uses 252 sessions of 375 minutes, forex uses 252 trading days of 24 hours, and crypto/underlying proxies use 365 continuous calendar days. Daily and weekly candles use 252/52 periods for session markets and 365/(365/7) periods for continuous markets. Unknown symbols retain an explicit 252-day continuous fallback, which is returned as `UNRESOLVED` so results do not hide the assumption.

For NSE/BSE bars spanning multiple calendar days, annualization now scales 252 sessions by `1440 / bar_minutes` (with weekly bars fixed at 52), rather than incorrectly scaling each multi-day candle against one 375-minute session. The shared performance-metrics function rejects invalid annualization/risk-free-rate inputs and non-finite equity or trade values before calculating a report.

The binary-options replay now holds equity flat between entry and expiry, then applies the win/loss/tie result at the settlement timestamp. It serializes trades so no new signal is evaluated until the expiry bar has settled. The curve does not estimate a contract's changing value while open. Payout inputs are restricted to the documented 20–100% range, and trades are skipped once available cash falls below the fixed stake so simulated cash cannot become negative from oversized stakes.

The existing `WalkForwardValidator` runs a fixed rule-based strategy on sequential test segments. It does not fit an ML model. All prior candles are supplied as rolling-feature warm-up context, but only OOS bars can generate trades or appear in the OOS equity curve. Its result carries an explicit method label, warm-up policy, and `model_training_performed: false` so consumers can distinguish this segmented simulation from ML walk-forward training.

When a fitted ML model is explicitly supplied to either event-driven backtest, inference exceptions and prediction-count mismatches now stop the run instead of silently changing it into a rules-only evaluation. Results identify ML inference as `USED`, `NOT_PROVIDED`, or `NOT_FITTED`. The binary-options path also indexes one prediction without relying on array truthiness, which is ambiguous for NumPy arrays.

For OHLCV entries, the simulator now recomputes stop risk, reward/risk ratio, and the approved quantity at the adverse simulated fill price before opening a position. If that fill leaves invalid risk geometry or fails the reward/risk gate, the entry is skipped. Sizing is still based on the configured stop level and does not model an execution gap through the stop beyond the engine's adverse stop-gap fill rule.

## Scope and verification

- No historical data, ledgers, policies, model weights, or prior reports were rewritten.
- The evaluation runner now writes a fresh timestamped Markdown/JSON report folder under `reports/evaluations/`; it reads the candidate model and any stored walk-forward JSON without writing into the model directory, and it no longer overwrites `reports/model_evaluation.md`.
- The training script validates model IDs as a single safe path component, uses microsecond-resolution candidate versions, and creates staging directories with overwrite refusal. No training run was started.
- Research-only NSE/BSE provider instances can now read the existing candle cache without persisting newly fetched bars; the training helper opts out of cache writes, and candidate artifacts are rooted at the project directory. Normal provider instances retain cache persistence by default.
- No model was trained or promoted; no workers, paper trading, or trading activity were started.
- The revised source path was reviewed, but tests and a fresh data evaluation were not run. Existing numeric reports therefore remain unverified under the corrected chronological split.
