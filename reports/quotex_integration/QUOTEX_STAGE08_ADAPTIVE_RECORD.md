# JARVIS Quotex Stage 08 — Adaptive Predictive Intelligence Record

**Status:** Implemented & Isolated-Suite Verified (Awaiting Genuine User-Exported Quotex CSV/JSON Data)  
**Repository:** `D:\ant`  
**Isolated Research Root:** `D:\ant_neural_research\quotex`  
**Stage 08 Backups:** `D:\ant\backups\quotex_stage08` (17 files preserved)  
**Record Path:** `D:\ant\reports\quotex_integration\QUOTEX_STAGE08_ADAPTIVE_RECORD.md`

---

## 1. Executive Summary

Stage 08 extends Stage 07's Supervised, Unsupervised, and Isolated RL foundations into an empirically grounded **Adaptive Predictive Intelligence** system:

- **Resolved-Outcome Accountability & Dynamic Adaptive Trust:** Every expert, instrument specialist, pattern, horizon, discovered cluster, RL action/abstention decision, and unified prediction track now earns or loses influence strictly from genuine resolved directional outcomes with Beta-Binomial shrinkage (`MIN_PROVEN_OBS=12`), Brier/ECE calibration penalties, chronological stability, recent deterioration detection, anti-dominance weight caps (`MAX_EXPERT_WEIGHT_SHARE=0.40`), and zero `OTC` / `NON_OTC` cross-leakage.
- **Abstention-Capable Multi-Horizon Intelligence (`5m / 15m / 30m / 1h`):** `QuotexHorizonIntelligence` now integrates genuine per-horizon precision, coverage, Brier score, ECE, chronological stability, uncertainty, and RL alignment, cleanly returning `should_abstain=True` / `recommended_horizon="ABSTAIN"` instead of forcing a prediction when evidence or uncertainty thresholds fail.
- **Non-Path Provenance Hardening:** `QuotexDataImporter._infer_source_origin()` and `classify_series_provenance()` enforce 9-field auditable observation records and multi-factor content/attestation verification—removing path-only promotion to `VERIFIED_GENUINE`.
- **Genuine 90% Accuracy Standard:** **NOT YET ACHIEVED / NOT CLAIMED.** Production `D:\ant\data\universe\quotex\` contains no external genuine user-exported Quotex datasets yet; live official Quotex feeds remain unavailable; all trading/promotion safety locks remain intact.

---

## 2. Capabilities Implemented & Integrated (Stage 08 Requirements 1–8)

1. **Resolved-Outcome Intelligence ([quotex_outcome_intelligence.py](file:///D:/ant/intelligence/quotex/quotex_outcome_intelligence.py), [quotex_outcome_evaluator.py](file:///D:/ant/intelligence/quotex/quotex_outcome_evaluator.py)):**
   - `QuotexOutcomeEvaluator.resolve_pending_outcomes()` persists component votes (`expert_votes`, `multi_expert_lean`, `dominant_pattern_ids`, `unsupervised_cluster_id`, `rl_recommended_action`, `rl_should_abstain`, `unified_dominant_paradigm`, `model_source`) and requires `VERIFIED_GENUINE` on both prediction and resolution bars.
   - `QuotexOutcomeIntelligence.analyze_outcomes()` tracks separate causal histories across `by_instrument`, `by_timeframe`, `by_horizon`, `by_regime`, `by_cluster`, `by_pattern`, `by_expert`, `by_regime_expert`, `by_specialist`, `by_rl_policy` (`abstain_audit` without ever counting `HOLD` as a directional win), and `by_unified_system`.
2. **Adaptive Trust & Expert Weighting ([quotex_adaptive_trust.py](file:///D:/ant/intelligence/quotex/quotex_adaptive_trust.py), [quotex_experts.py](file:///D:/ant/intelligence/quotex/quotex_experts.py)):**
   - `QuotexAdaptiveTrustEngine` enforces `PRIOR_STRENGTH=14.0`, keeps unproven components (`n < 12`) in `"EXPERIMENTAL"` (`multiplier <= 1.0`), demotes degraded/deteriorating components (`"DEGRADED"` down to `0.35x`), boosts proven stable components (`"PROVEN"` / `"HIGH_TRUST"` up to `1.50x` capped at `0.40` group share), ignores non-genuine records completely, and wires into `QuotexMultiExpertAggregator.evaluate_and_aggregate(..., adaptive_trust_multipliers=...)`.
3. **Multi-Horizon Intelligence & Abstention ([quotex_horizon_confidence.py](file:///D:/ant/intelligence/quotex/quotex_horizon_confidence.py), [quotex_prediction.py](file:///D:/ant/intelligence/quotex/quotex_prediction.py)):**
   - `QuotexHorizonIntelligence.evaluate_horizons()` incorporates `resolved_horizon_metrics` (`resolved_precision_pct`, `resolved_coverage_pct`, `resolved_brier`, `resolved_ece`, `resolved_stability`), `rl_recommendation`, and prediction uncertainty, returning `"ABSTAIN"` when no horizon clears sufficiency thresholds. `QuotexPredictionEngine.predict_multi_horizon()` forwards causal resolved horizon stats and surfaces `should_abstain` / `recommended_optimal_horizon`.
4. **Regime-Conditioned Learning ([quotex_unsupervised.py](file:///D:/ant/intelligence/quotex/quotex_unsupervised.py), [quotex_unified_orchestrator.py](file:///D:/ant/intelligence/quotex/quotex_unified_orchestrator.py), [quotex_prediction.py](file:///D:/ant/intelligence/quotex/quotex_prediction.py)):**
   - `QuotexUnsupervisedEngine` computes per-cluster chronological validation (`cluster_validated`), transition velocity (`regime_transition_detected`, `regime_transition_velocity`), and unfamiliar-regime `confidence_penalty`.
   - `QuotexUnifiedLearningOrchestrator` passes `.tail(24)` causal rows + `resolved_cluster_trust`, only permitting cluster odds nudges when both `cluster_predictive_utility_verified` and `current_cluster_validated` pass, and shrinks degraded instrument specialists toward track fallback.
5. **Reinforcement Learning Improvement ([quotex_rl_agent.py](file:///D:/ant/intelligence/quotex/quotex_rl_agent.py)):**
   - `QUOTEX-RL-POLICY-v2.0` adds 12-dim context (`uncertainty`, `seq_trend_persistence` with backward-compatible slice handling for v1.0 policies), uncertainty- and opportunity-cost-aware `compute_step_reward()`, regime-conditioned `LinUCB` residuals (`regime_thetas`), chronologically tuned `abstention_margin` (with `>= 20%` anti-hacking coverage constraint), and `eval_by_regime` telemetry.
6. **Autonomous Evolution Upgrade ([quotex_autonomous_controller.py](file:///D:/ant/intelligence/quotex/quotex_autonomous_controller.py)):**
   - Adds `ADAPTIVE_TRUST_REBALANCING` and `MULTI_HORIZON_SELECTION_AND_ABSTENTION` to `HYPOTHESIS_CATALOG`, integrates `QuotexOutcomeIntelligence` + `QuotexAdaptiveTrustEngine` in `_diagnose_weakness()` and causal `_score_unit_with_policy()`, and updates next-opportunity discovery safely under bounded compute budgets.
7. **Genuine Data & Non-Path Provenance ([importer.py](file:///D:/ant/market_data/providers/quotex/importer.py), [quotex_data_validator.py](file:///D:/ant/intelligence/quotex/quotex_data_validator.py), [provider.py](file:///D:/ant/market_data/providers/quotex/provider.py), [quotex_importer.py](file:///D:/ant/intelligence/quotex/quotex_importer.py), [quotex_provider.py](file:///D:/ant/intelligence/quotex/quotex_provider.py)):**
   - Adds CSV delimiter auto-detection (`;`, `\t`, `,`), extended JSON root keys (`candles`/`data`/`history`/`bars`/`ohlc`), full 9-field audit metadata, explicit `attest_genuine_export` gating (path alone classifies unattested files as `"UNATTESTED_LOCAL_FILE"` -> `"UNKNOWN_PROVENANCE"`), and multi-bar structural anti-fixture checks (rejecting flat and zero-wick arithmetic ramp files even when attested).
8. **Desktop Intelligence Integration ([service_controller.py](file:///D:/ant/desktop/service_controller.py), [quotex_tab.py](file:///D:/ant/desktop/quotex_tab.py), [__init__.py](file:///D:/ant/intelligence/quotex/__init__.py)):**
   - Exposes `chk_qx_attest_genuine` (default unchecked), `table_qx_adaptive_trust`, explicit separation of `[GENUINE OUTCOME EVIDENCE]` vs `[ISOLATED RESEARCH STATUS]`, horizon abstention readouts, uncertainty breakdown, and adaptive trust refresh upon outcome resolution.

---

## 3. Isolated Verification Evidence (`task-27159`)

- **Command:** `D:\ant\.venv\Scripts\python.exe D:\ant_neural_research\quotex\verify_stage08_adaptive.py` (after `py_compile` across all 18 files)
- **Sandbox Root:** `D:\ant_neural_research\quotex\stage08_sandbox` (`QT_QPA_PLATFORM=offscreen`)
- **Result:** `Command exited with code 0` (`"stage08_verification": "PASSED"`, duration `16s`)

### Observed Metrics
- **Provenance Non-Path & Content Guard:** `unattested_origin="UNATTESTED_LOCAL_FILE"` (`unattested_tier="UNKNOWN_PROVENANCE"`), `attested_origin="OPERATOR_VERIFIED_EXPORT"`, `robotic_ramp_tier="TEST_FIXTURE"` (blocked despite explicit attestation).
- **Resolved Outcome & Adaptive Trust:**
  - `genuine_resolved_directional_total=20`, `excluded_non_genuine_outcomes=5`
  - `OTC market_structure`: `HIGH_TRUST`, `mult=1.3258`
  - `OTC trend` (recent drop `+66.67pp`): `DEGRADED`, `mult=0.35`
  - `OTC pattern_memory` (`n=5`): `EXPERIMENTAL`, `mult=1.0`
  - `NON_OTC` resolved count: `0` (zero OTC or poison leakage); `rl_avoided_loss_pct=100.0`
- **Multi-Horizon Abstention:** `abstain_gate="ABSTAIN"`, `valid_selection="15m"`, `mh_should_abstain=true`
- **Unified / RL / Regime:** `unified_status="UNIFIED_ACTIVE"`, `rl_eval_avg_reward=0.078978` vs `rl_baseline_avg_reward=-0.91453`, `unsup_cluster_validated=false`, `unsup_confidence_penalty=0.28`, `autonomous_step_status="REJECTED"`
- **Desktop UI Widget:** `attest_default_checked=false`, `signal="HOLD"`, `recommended_horizon="ABSTAIN"`, `adaptive_trust_table_rows=19`

---

## 4. Safety Flags, Protected Assets & Stage 08 Source Checksums

### Runtime Safety Flags (`core.config.settings`)
- `ENABLE_LIVE_TRADING=false`
- `ENABLE_AUTONOMOUS_PAPER_TRADING=false`
- `ENABLE_NEURAL_SHADOW=false`
- `ENABLE_MODEL_AUTO_PROMOTION=false`
- `ENFORCE_RISK_TOKENS=true`
- `ENABLE_LOCAL_BRIDGE=false`

### Protected Production Assets (`all_match: true`)
| File | Match | SHA-256 |
| :--- | :---: | :--- |
| `D:\ant\data\paper_trading\paper_risk_state.json` | `true` | `b635ea3744a383929230812512ab1a1fd3a465716111d0cfe3f8d4b0baa4bbf7` |
| `D:\DualMind\data\dualmind.db` | `true` | `796def87af9c70563f6d2e98e3765f64cca4ef3b30bda2b97687111a6279b6f0` |
| `D:\ant\data\universe\quotex\import_history.jsonl` | `true` | `b05f70aab831435a07d3538921e5d7bb53736ad28533b19f634791624789bcec` |
| `D:\ant\data\universe\quotex\candles\QUOTEX_EURUSD__5m.json` | `true` | `33f410bd75056e5ecd3b10c8b965cc4e955e5502256bc5063c56ed11d179c733` |
| `D:\ant\data\universe\quotex\candles\QUOTEX_BTCUSD_QX__5m.json` | `true` | `ffe1c88fcc97fc7024b95b69793e9ed0038d576f7c8e922ab64614f21b1b4145` |

### Stage 08 Created & Modified Files (18 Files; `quotex_accuracy_engine.py` unchanged)
| File | Bytes | SHA-256 |
| :--- | :---: | :--- |
| `D:\ant\intelligence\quotex\quotex_outcome_intelligence.py` | 22,420 | `b2566f1e2e13b57bb8f54ff4284248df6ee03e8bc37190cb65a23d28ed06f03f` |
| `D:\ant\intelligence\quotex\quotex_adaptive_trust.py` | 18,753 | `8756c1dd1651973f8d30e4985e48f70ce52384134d1720dee6fa6b9643c95956` |
| `D:\ant\intelligence\quotex\quotex_outcome_evaluator.py` | 21,868 | `e35d8cb896dcac918a62f4f3737386f028bfada8127e07cbda3b4e8f5e545199` |
| `D:\ant\intelligence\quotex\quotex_experts.py` | 49,071 | `f58e222b4d43607d8a2fc6d2fe55d07781f203202defdbd27274f775305259a7` |
| `D:\ant\intelligence\quotex\quotex_horizon_confidence.py` | 44,475 | `6f91763c6d18e14c7e1804f1769c82796438fbf3c1df6e7cb8b2c9f58241d604` |
| `D:\ant\intelligence\quotex\quotex_unsupervised.py` | 49,088 | `789a01c0ca273f0bd995f79d871989d8ab49b40a812834e29d7bd3e016a4cfc8` |
| `D:\ant\intelligence\quotex\quotex_rl_agent.py` | 60,114 | `8076456e90a43a547a9e9ef123a3b8e8395744af5d6f74d34e57d349562d4549` |
| `D:\ant\intelligence\quotex\quotex_unified_orchestrator.py` | 28,140 | `e42556a344983187cfcb47f054e6e402de661f910c9c9c56ca2d8e29ed11cd03` |
| `D:\ant\intelligence\quotex\quotex_prediction.py` | 50,501 | `2b3a552650c872bfa72c8d060d8e6ac44796cbb1c04e97bec9b9c781463d79e0` |
| `D:\ant\intelligence\quotex\quotex_autonomous_controller.py` | 95,898 | `9016cf0f041539decdeb126dcb8f9a0b4f8a4709d8ef9228146fb47290891e14` |
| `D:\ant\intelligence\quotex\quotex_data_validator.py` | 15,322 | `9d5634c67f5885b3333afe7d48531d3ee71e0021b40fb095974cec48a0e5fae6` |
| `D:\ant\intelligence\quotex\quotex_importer.py` | 4,705 | `e9f85c4ab2df7d7981ac3e4083953dbcf5dbde0c4c5083ce51e2bc713be2aa8b` |
| `D:\ant\intelligence\quotex\quotex_provider.py` | 11,523 | `01a559127652474693d4263e9d23c0640f38c0f504e60f2b5266ffda93439a5d` |
| `D:\ant\intelligence\quotex\__init__.py` | 4,293 | `3f13b1991664b4c5a55a84624348aee7cab1e85a6ae32b7511b1f33a233cdc1a` |
| `D:\ant\market_data\providers\quotex\importer.py` | 35,760 | `e71db8fdd8b32f24e9ac69cbce49442cce98b38d2fa927a581492c1a7e835b25` |
| `D:\ant\market_data\providers\quotex\provider.py` | 14,708 | `fbaedd193b9d270c582a47fa7f2e4ca2c4f6f8ec63f53a72e1bbabe0780412dc` |
| `D:\ant\desktop\service_controller.py` | 211,607 | `41ca013d458f46733eb35e2b2148164c2b732040eb00ed9c86af7db69759f47e` |
| `D:\ant\desktop\quotex_tab.py` | 77,935 | `920ec3c50bb216cf6777b945b8570aab6ba6bf4abfbcbad9ab65992e9b99d8fa` |

---

## 5. Remaining Limitations & Next Highest-Value Capability

- **Remaining Limitations:** Real-market genuine Quotex CSV/JSON datasets have not yet been imported into `D:\ant\data\universe\quotex\`, no official Quotex live market-data API exists, and Stage 08 verification reflects isolated fixture/sandbox validation rather than live genuine-market accuracy against the `>= 90%` (`n >= 1,000`, `coverage >= 20%`) acceptance target.
- **Next Highest-Value Development Capability (Stage 09 Roadmap):**
  **Walk-Forward Multi-Horizon Calibration & Context-Conditional Meta-Learner:** Once genuine user-exported Quotex series (`>= 500` resolved directional observations per track) are available, build a strictly out-of-sample walk-forward **Context-Conditional Meta-Calibrator** combining regime-conditioned expert posteriors, multi-horizon disagreement geometry, and isotonic probability calibration into explicit `(expected_precision, coverage)` operating frontiers—enabling automated low-coverage regime pruning without manual threshold guesswork.
