# QUOTEX EVOLUTION & NEURAL INTEGRATION REPORT

**Directive ID:** `JARVIS-QUOTEX-IMMEDIATE-03`  
**Modules:** `quotex_orchestrator.py`, `learning/evolution_engine.py`, `learning/evolution_models.py`

## 1. Architecture & Isolation

`QuotexEvolutionOrchestrator` connects Quotex into JARVIS's existing ML, Neural (`D:\ant_neural_research\environment\.venv_neural`), and Evolution Engine infrastructure (`AutonomousEvolutionEngine.run_quotex_evolution_cycle`, `get_quotex_evolution_telemetry`):

- **Strict Track Separation:** `QUOTEX_EVOLUTION_UNITS` trains and evaluates `OTC` (`QX_OTC_*`) and `NON_OTC` (`QX_NON_OTC_*`) strictly in separate panels without mixing OTC broker quotes with FX spot or crypto data.
- **Chronological 4-Way Purging & Embargo:** Splits labeled Quotex histories into `TRAIN` -> embargo -> `VAL_FIT` (Logistic stacker + Isotonic calibration) -> embargo -> `VAL_SELECT` (threshold optimization) -> embargo -> `LOCKED_HOLDOUT` (single-pass out-of-sample evaluation).
- **Model Zoo + PyTorch Neural Suite:** Evaluates `LightGBM_DirBin`, `XGBoost_DirBin`, `HistGB_DirBin`, `ExtraTrees_DirBin`, and subprocess PyTorch architectures (`ResMLP_DirBin`, `Causal1DTCN_DirBin`, `GRUSeq_DirBin`, plus `DAE` anomaly detection).
- **Zero Production Auto-Promotion:** Persists candidate artifacts only inside isolated `D:\ant_neural_research\quotex\models\` (`auto_promotion_enabled=False`, `promotion_status="RESEARCH_CANDIDATE_ONLY_AUTO_PROMOTION_DISABLED"`).

## 2. Isolated Evolution Cycle Output (Synthetic Fixture Verification)

Executed against `SANDBOX / research_root` on `720`-bar fixtures:

- **Cycle Count:** `1` | **Status:** `CONTINUE_EVOLUTION_BELOW_90`
- **Best Candidate:** `QX_NON_OTC_5M_H3_15M` (`QUOTEX:EURUSD`, `478` labeled rows: `262` train / `71` val_fit / `47` val_select / `83` holdout / `15` purged)
- **Models Trained:** `LightGBM_DirBin`, `XGBoost_DirBin`, `HistGB_DirBin`, `ExtraTrees_DirBin`, `ResMLP_DirBin`, `Causal1DTCN_DirBin`, `GRUSeq_DirBin` (`neural_status="TRAINED_RESMLP_TCN_GRU_DAE"`)
- **Locked Holdout Metrics (Fixture):** Directional Acc `63.793%` (`58` resolved directional at `69.88%` coverage), BUY `64.583%` (`48` calls), SELL `60.0%` (`10` calls), Wilson 95% CI `[50.93%, 74.95%]`, ECE `0.24623`, Brier `0.54496`
- **Failed Acceptance Gates:** `< 90.0%` accuracy, `< 1,000` resolved count (`58`), insufficient SELL sample diversity, `1 < 2` distinct instruments in track, ECE `> 0.12`.
- **Governance:** Candidate remained strictly isolated; `ENABLE_MODEL_AUTO_PROMOTION=False` preserved.
