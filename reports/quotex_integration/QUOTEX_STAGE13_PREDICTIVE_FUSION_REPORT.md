# JARVIS QUOTEX — STAGE 13: PREDICTIVE INTELLIGENCE FUSION AND DECISION OPTIMIZATION

**Directive:** STAGE 13 — PREDICTIVE INTELLIGENCE FUSION AND DECISION OPTIMIZATION  
**Repository:** `D:\ant`  
**Isolated Research Store:** `D:\ant_neural_research\quotex`  
**Sandbox Verification Root:** `D:\ant_neural_research\quotex\stage13_sandbox`  
**Status:** COMPLETED & VERIFIED IN ISOLATED SANDBOX  

---

## 1. Central Fusion Architecture

Stage 13 consolidates Stages 06–12 into a single central intelligence fusion and decision optimization layer implemented in [quotex_fusion_engine.py](file:///d:/ant/intelligence/quotex/quotex_fusion_engine.py) (`QuotexPredictiveFusionEngine`, schema `QUOTEX-FUSION-v1.0`) and wired cleanly into the core prediction pipeline ([quotex_prediction.py](file:///d:/ant/intelligence/quotex/quotex_prediction.py)) and unified orchestrator ([quotex_unified_orchestrator.py](file:///d:/ant/intelligence/quotex/quotex_unified_orchestrator.py)) without duplicating models or ledgers.

```
[Market Structure + MTF + Patterns + Memory + ML + Neural Research + External Context + Unsupervised + RL + Outcomes]
                                           │
                                           ▼
                      QuotexPredictiveFusionEngine (QUOTEX-FUSION-v1.0)
     ├─ Contextual Reliability & Trust   (QuotexAdaptiveTrustEngine + QuotexOutcomeIntelligence)
     ├─ Contextual Log-Odds Weighting    (QuotexMultiExpertAggregator + Equal-Weight Baseline)
     ├─ 8-Channel Contradiction Engine   (Severity Classification + Anti-Forced-Consensus)
     ├─ Leak-Free Calibration & Drift    (QuotexConfidenceCalibrator + Wilson 95% CI)
     ├─ 7-State Decision/Abstention Opt  (BUY | SELL | HOLD | NO_TRADE, transparent coverage)
     ├─ Multi-Horizon Overlap Manager    (QuotexHorizonIntelligence)
     └─ Traceable Grounded Explanation   (strictly active sources only)
```

---

## 2. Existing Experts Integrated

All **8 predictive experts** (`ALL_FUSION_EXPERTS`) and cross-paradigm signals are unified:
- `market_structure`, `trend`, `reversal`, `volatility`, `pattern_memory`, `ml_ensemble`, `neural_candidate`, and Stage 12 `"external_context"`, plus Unsupervised regime familiarity (`QuotexUnsupervisedEngine`) and RL policy advisories (`QuotexRLResearchEngine`).

---

## 3. Contextual Expert Reliability System

Upgraded [quotex_outcome_evaluator.py](file:///d:/ant/intelligence/quotex/quotex_outcome_evaluator.py), [quotex_outcome_intelligence.py](file:///d:/ant/intelligence/quotex/quotex_outcome_intelligence.py), and [quotex_adaptive_trust.py](file:///d:/ant/intelligence/quotex/quotex_adaptive_trust.py):
- Outcome records now preserve `volatility_condition`, `session_window`, `candle_vs_external_agreement`, `macro_event_risk`, `external_context_uncertainty`, `expert_disagreement`, and `calibration_reliable`.
- `compute_component_metrics` computes **overlap-adjusted independent evidence** (`n_effective_independent`, `effective_wins`, weighted Bayesian posterior, Brier, calibration ECE, chronological stability, and Wilson CI conservatively floored on independent counts) across `instrument`, `OTC/NON_OTC`, `timeframe`, `horizon`, `regime`, `volatility_condition`, `session_window`, `direction`, `provenance_tier`, and `by_context_expert`.
- Unproven components (`n_effective_independent < 12`) remain strictly `EXPERIMENTAL` with `multiplier <= 1.0`, even when overlapping cluster counts appear larger.

---

## 4. Contextual Expert Weighting & Equal-Weight Comparison

- `compute_contextual_fusion_weights` combines shrinkage-protected contextual reliability (`get_contextual_expert_profile`) with regime, exhaustion, volatility-transition, memory-ESS, external freshness/OTC isolation, and verified neural OOS status (`<= 0.40` anti-dominance share cap, `[0.35, 1.55]` combined multipliers).
- [quotex_experts.py](file:///d:/ant/intelligence/quotex/quotex_experts.py) computes `equal_weight_p_up` and `fusion_vs_equal_delta` alongside contextual log-odds probabilities on every fusion evaluation.

---

## 5. Eight-Channel Contradiction & Agreement Intelligence

`QuotexPredictiveFusionEngine.analyze_contradictions` evaluates and classifies:
1. `MTF_HTF_LTF_DISAGREEMENT`
2. `STRUCTURE_VS_MODEL_DISAGREEMENT`
3. `EXTERNAL_VS_CANDLE_DISAGREEMENT` (strictly disabled for `QUOTEX_OTC`)
4. `SUPERVISED_VS_RL_DISAGREEMENT`
5. `PATTERN_VS_REGIME_DISAGREEMENT`
6. `EXPERT_DIRECTIONAL_SPLIT` (distinguishes benign same-side confidence spread from directional split)
7. `SUDDEN_DISAGREEMENT_SURGE` (vs trailing per-symbol baseline)
8. `STALE_OR_UNRELIABLE_SOURCE_CONFLICT`

Material `CRITICAL` or compounded `HIGH` conflicts set `should_refuse_consensus=True` rather than forcing consensus.

---

## 6. Probability Calibration & Drift Controls

Enhanced `QuotexConfidenceCalibrator` in [quotex_horizon_confidence.py](file:///d:/ant/intelligence/quotex/quotex_horizon_confidence.py):
- `fit_chronological_calibrator`: fits L2-regularized Platt/logistic scaling strictly on earlier genuine outcomes (`train_fraction=0.65`, weighted by `effective_independent_weight`) and evaluates OOS on chronologically later outcomes, rejecting calibration parameters that fail to improve Brier score or lack `effective_independent_n >= 20`.
- `detect_calibration_drift`: tracks early-vs-late chronological ECE and accuracy shifts, shrinking confidence toward `0.50` upon drift.
- `calibrate_decision`: outputs both `raw_model_confidence` and `calibrated_ci_95_pct` (95% Wilson CI) and prohibits synthetic observations.

---

## 7. Intelligent Abstention & Decision Optimization

`QuotexPredictiveFusionEngine.evaluate_decision_and_abstention` maps each setup into one of 7 explicit categories (`DECISION_CATEGORIES`):
- `DIRECTIONALLY_PROMISING` (`BUY`/`SELL`)
- `INSUFFICIENT_EVIDENCE` (`HOLD`/`NO_TRADE`)
- `CONFLICTING_EVIDENCE` (`HOLD`)
- `UNFAMILIAR_MARKET` (`HOLD`/`NO_TRADE`)
- `POOR_DATA_QUALITY` (`HOLD`/`NO_TRADE`)
- `HIGH_EVENT_RISK` (`HOLD`)
- `UNRELIABLE_CALIBRATION` (`HOLD`)

Every abstention is logged cleanly to isolated `research_root / "fusion" / "fusion_telemetry.json"` tracking directional coverage vs abstention rate transparently.

---

## 8. Multi-Horizon Coordination

`QuotexHorizonIntelligence.evaluate_horizons` across `5m`, `15m`, `30m`, and `1h` identifies:
- `SHORT_REVERSAL_IN_HTF_TREND`, `CONFLICTING_HORIZONS`, `VOLATILITY_PROPAGATION_TREND`, `TREND_CONTINUATION_MULTI_HORIZON`, and `MIXED_OR_NEUTRAL_HORIZONS`.
- Computes `overlap_equivalent_independent_obs` explicitly warning that simultaneous horizon predictions overlap temporally and are NOT independent statistical samples.

---

## 9. Learning Paradigms & Autonomous Improvement Integration

- **Supervised / Unsupervised / RL**: Fusion connects supervised contextual expert scores, unsupervised unfamiliarity/provider-degradation separation, and RL abstention/horizon policy while keeping RL strictly non-executable and neural models research-only.
- **Autonomous Controller** ([quotex_autonomous_controller.py](file:///d:/ant/intelligence/quotex/quotex_autonomous_controller.py)): Extended `EXPERT_MULTIPLIER_KEYS` with `"external_context"`, extended `HYPOTHESIS_CATALOG` (`13` bounded hypotheses) with `FUSION_CONTRADICTION_ABSTENTION`, `CALIBRATION_AND_DRIFT_GUARD`, and `CONTEXTUAL_EXPERT_WEIGHT_REBALANCE`, and tracked `high_disagreement_error_share` inside `_analyze_unexplained_errors`.

---

## 10. Grounded Explanations & Desktop Workspace

- `QuotexPredictiveFusionEngine.build_grounded_explanation` records supporting/contradicting active experts, exact weights/shares, reliability status, calibration provenance, external context status, and abstention trace while explicitly omitting inactive/unproven sources.
- [service_controller.py](file:///d:/ant/desktop/service_controller.py) (`get_quotex_fusion_snapshot`, `run_quotex_fusion_analysis`) and [quotex_tab.py](file:///d:/ant/desktop/quotex_tab.py) add the **`Predictive Fusion`** subtab rendering decision category banner, equal-weight baseline delta, expert contribution matrix, 8-channel contradiction diagnostics table, and async Fusion execution.

---

## 11. Verification Evidence (`verify_stage13_fusion.py`)

Compiled all 12 modules (`py_compile` exit `0`) and ran `verify_stage13_fusion.py` (`QT_QPA_PLATFORM=offscreen`) in `D:\ant_neural_research\quotex\stage13_sandbox` (`exit code 0`):

| Test Suite | Result | Verified Metrics |
| --- | --- | --- |
| `T1_contextual_reliability_and_overlap` | PASS | `overlap_n_raw=20`, `overlap_n_eff=10.0` kept strictly `EXPERIMENTAL`; after independent outcomes added (`n_eff=20.0`), `market_structure` reached `HIGH_TRUST` (`1.449x`), `1` synthetic fixture excluded. |
| `T2_contradiction_and_abstention` | PASS | Detected `CRITICAL` (`6` material conflicts) -> `CONFLICTING_EVIDENCE`; event spike -> `HIGH_EVENT_RISK`; structural break -> `UNFAMILIAR_MARKET`; all 7 categories verified. |
| `T3_chronological_calibration_and_drift` | PASS | `VALIDATED_OOS`, OOS `val_cal_brier=0.22439` improved vs `val_raw_brier=0.54868`; `CALIBRATION_DRIFT_DETECTED` caught `27.78pp` drop. |
| `T4_prediction_multi_horizon_and_auto` | PASS | `EURUSD`: `BUY` (`DIRECTIONALLY_PROMISING`), `EURUSD_OTC`: `HOLD` (`otc_ext_active=False`), `BTCUSD_QX`: `BUY` (`btc_equal_weight_delta=+0.074`), multi-horizon `TREND_CONTINUATION_MULTI_HORIZON` (`overlap_equiv=1.45`), `13` controller hypotheses verified. |
| `T5_desktop_fusion_ui` | PASS | `QuotexWorkspaceWidget` + `DesktopServiceController` rendered `8` expert rows, conflict table, and `Fused Prediction: BUY [DIRECTIONALLY_PROMISING]` banner cleanly. |

---

## 12. Backups, File Hashes & Protected-Asset Integrity

Backups and manifests (`baseline_sha256.json`, `post_edit_sha256.json`) are stored in `D:\ant\backups\quotex_stage13\`.

| File | Baseline SHA-256 | Post-Edit SHA-256 |
| --- | --- | --- |
| `intelligence\quotex\quotex_fusion_engine.py` | *(new)* | `19c95895d229a2692de6877fb3aabdf149ca5e26d1b8c3730954e8f5c110dd7e` |
| `intelligence\quotex\quotex_outcome_evaluator.py` | `631bc7740ffa31ba4c8dba8d9a960b0872cac43507f720006d91d1d69ec974db` | `a07ab6805248f73259b27793327d60a69691823cb566a8e3790fb67ce62b19c4` |
| `intelligence\quotex\quotex_outcome_intelligence.py` | `63df15f3714268d2b28e8d3eaaff9ec41daec54327225d5fb3ddd4656c181142` | `74bb4ae9a1156806d4786af9dc614aa5538a1bfd4d4e2466254ecdde8820201f` |
| `intelligence\quotex\quotex_adaptive_trust.py` | `8756c1dd1651973f8d30e4985e48f70ce52384134d1720dee6fa6b9643c95956` | `b14755bbcbdede21b509ed9e571d243d3e17639071133fb9296ba8941936e494` |
| `intelligence\quotex\quotex_horizon_confidence.py` | `6f91763c6d18e14c7e1804f1769c82796438fbf3c1df6e7cb8b2c9f58241d604` | `bd7e32e5c2f547a010f15ec43d90e4f4cba1cfa5c4bba95dcdb9b378714c3188` |
| `intelligence\quotex\quotex_experts.py` | `3d5c198ff058c8c5239eafb180d0c110647329e407c213ab649b410b1bcfe6cb` | `6ac9d0a22de89b98e737d87bf431a6c358afe76abd5d002fc031f4cbc7fbee2a` |
| `intelligence\quotex\quotex_prediction.py` | `83bde430b330985bc2337503d0ae0d3ae2819b9e0b132c7a3269e7152439c539` | `51adc51bdcf27e0c4f6f1194b69ef22b0ec2480add84d05855a9edbbd966d626` |
| `intelligence\quotex\quotex_unified_orchestrator.py` | `663ff650c4fc1730a9f01e879c393f4ef976dbe74df7baab0e2d5b0ca3b4ee14` | `21bd1dc525d07822247f1d974d143ba6764e33837261e13f694ada621eae6ab8` |
| `intelligence\quotex\quotex_autonomous_controller.py` | `fba59952538a7d2093d6bd11130f9156fb1bfd46c9e61b02df8846a5d2a39136` | `b6523951985fbd96db8390139d06127fda2a22668d45e473dd8b771afbcc6d91` |
| `intelligence\quotex\__init__.py` | `6954d91e2a77a78a9fb4152864a9b7d1d05f4eebf7f85909ce9d208a295e292b` | `efe8980dea11e014dd4695f4d3724631153d9828104f1fbf731c9a3bad0b6290` |
| `desktop\service_controller.py` | `13d745ee4673d6c05653753b5dedf7ef32dc60d5a4facfb8548c83fc62d4b506` | `0e1f78a5f39c9fc50cd1635ef5a6a25d6c83812273ee668bc4aac99dc3874dba` |
| `desktop\quotex_tab.py` | `209d156d636bd1bf6bb6f9d38b1f6b173c70fcadb889b0e1a89366496232414d` | `0486ad184256baca13c874a274de3978e4d2a4d2b1400a31527c8b76f7b7799b` |

### Protected Assets & Safety Flags
- All 6 safety flags preserved (`ENABLE_LIVE_TRADING=False`, `ENABLE_AUTONOMOUS_PAPER_TRADING=False`, `ENABLE_NEURAL_SHADOW=False`, `ENABLE_MODEL_AUTO_PROMOTION=False`, `ENFORCE_RISK_TOKENS=True`, `ENABLE_LOCAL_BRIDGE=False`).
- **Stage 13 Verification Zero-Mutation Check:** All `5/5` protected baseline files were **byte-for-byte unchanged (`before_stage13_run == after_stage13_run`)** during Stage 13 execution.
- Historical baseline comparison: `D:\DualMind\data\dualmind.db`, `import_history.jsonl`, `QUOTEX_EURUSD__5m.json`, and `QUOTEX_BTCUSD_QX__5m.json` match the `2026-12-14` hashes (`4/5`). `D:\ant\data\paper_trading\paper_risk_state.json` had an earlier prior modification timestamped `2026-12-17 21:48:48` (`updated_at: 2026-12-17T16:18:48.137309+00:00`, hash `370287502381f274a1d0ff0ddd1e59305c5efa8554252f37ef893a63b7b53fee`, retaining `OVER_LIMIT_HALTED` and existing balances) before Stage 13's resumed execution on `2026-12-18`.

---

## 13. Honest Remaining Limitations

1. **Genuine Out-of-Sample Accuracy Target (90%) Not Claimed:** Live/production genuine resolved directional Quotex outcomes remain insufficient in volume, so contextual experts default conservatively to `EXPERIMENTAL` (`<= 1.0x` trust boost) and chronological Platt calibration (`fit_chronological_calibrator`) requires `effective_independent_n >= 20.0` before leaving conservative baseline mode.
2. **Scoped Verification Only:** Per Stage 13 efficiency rules, only compilation (`py_compile`) and the targeted sandbox verification suite (`verify_stage13_fusion.py`) ran; full repository pytest suites and long-duration live soaks were not run.
