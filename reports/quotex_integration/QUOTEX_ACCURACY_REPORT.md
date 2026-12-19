# QUOTEX ACCURACY REPORT

**Directive ID:** `JARVIS-QUOTEX-IMMEDIATE-03`  
**Modules:** `quotex_outcome_evaluator.py`, `quotex_accuracy_engine.py`

## 1. Immutable Outcome Resolution Architecture

- `QuotexOutcomeEvaluator` maintains append-only ledgers: `quotex_predictions.jsonl` and `quotex_outcomes.jsonl` inside the isolated `resolve_storage_path` directory (`assert_isolated_storage_write` enforced).
- Failed predictions are never deleted or suppressed.
- Pending predictions resolve ONLY against subsequent closed Quotex candles of the exact same `canonical_symbol` whose `candle_close_utc >= expected_expiry_utc`. External Forex or Binance prices are never used (`resolution_source="QUOTEX_QUOTEX_IMPORT"`).
- `HOLD` and `NO_TRADE` calls are excluded from directional win counts (`Directional Accuracy = Correct (BUY + SELL) / Resolved (BUY + SELL) * 100`).

## 2. Sandbox Walk-Forward Measurement (Synthetic Test Fixture Only)

On the isolated 720-bar `TEST_SYNTHETIC_IMPORT_FIXTURE` walk-forward verification (`range(200, 620, 10)` across `QUOTEX:EURUSD_OTC` and `QUOTEX:EURUSD` on `5m -> 15m`):

| Metric | Measured Fixture Value |
|---|---:|
| Total Predictions Recorded | `84` |
| Resolved Predictions | `84` |
| Resolved Directional (`BUY + SELL`) | `48` |
| Overall Directional Accuracy | `68.75%` |
| Independent `BUY` Accuracy | `56.25%` (`16` BUY calls) |
| Independent `SELL` Accuracy | `75.00%` (`32` SELL calls) |
| Directional Coverage | `57.14%` |
| `NON_OTC` Subgroup Accuracy | `72.73%` (`33` directional; BUY `58.33%`, SELL `80.95%`) |
| `OTC` Subgroup Accuracy | `60.00%` (`15` directional; BUY `50.00%`, SELL `63.64%`) |
| Qualification Status | `PRELIMINARY_INSUFFICIENT_SAMPLE` |
| `target_90_achieved` | `False` |

*Disclosure:* Figures above derive exclusively from the isolated `TEST_SYNTHETIC_IMPORT_FIXTURE` verification dataset. Because `48 < 1,000` required resolved directional predictions, the 90% acceptance gate properly stays unachieved (`False`) and does not claim 90% accuracy.
