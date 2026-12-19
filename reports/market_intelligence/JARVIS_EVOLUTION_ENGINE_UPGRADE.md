# JARVIS — AUTONOMOUS EVOLUTION ENGINE V2 UPGRADE

**Modified Production Files (Backed Up First):**
- [`D:\ant\learning\evolution_engine.py`](file:///D:/ant/learning/evolution_engine.py) (`bak` → `D:\ant\backups\market_intelligence_02\evolution_engine.py.bak`)
- [`D:\ant\desktop\service_controller.py`](file:///D:/ant/desktop/service_controller.py) (`bak` → `D:\ant\backups\market_intelligence_02\service_controller.py.bak`)
- [`D:\ant\desktop\main_window.py`](file:///D:/ant/desktop/main_window.py) (`bak` → `D:\ant\backups\market_intelligence_02\main_window.py.bak`)

---

## 1. Architectural Upgrades Built into `AutonomousEvolutionEngine`

1. **Separated Multi-Horizon Programme Runner (`run_market_intelligence_v2_programme`):**
   - Preserves Cycles 1–8 checkpoints (`evolution_state.json`) untouched while adding isolated Stage-1 / Stage-2 multi-source persistence inside `D:\ant_neural_research\evolution\mi_v2_state.json`, `mi_v2_audit.jsonl`, and `D:\ant_neural_research\intelligence\units\`.
   - Automates the full Section 7 intelligence cycle: refresh real public sources (`acquire_*`) → compute separated Market x Horizon V4 intelligence panels → Train-only feature selection → train diverse ensemble (`LightGBM`, `XGBoost`, `HistGB`, `ExtraTrees`, `MarkovRegimeTransition`, `QuantileSkew_Q20_50_80`, PyTorch `ResMLP`, `Causal1DTCN`, `GRU`, `DAE`) → fit `VAL_FIT` calibrator & correctness meta-labeler → search `VAL_SELECT` policy → single-pass `LOCKED_HOLDOUT` gate verification → Stage-2 gap-driven Lead-Lag / Confluence + Magnitude-Weighted follow-up!
2. **Proportional Daily-Track Minimum-Side Guard in `optimize_thresholds_on_val_select`:**
   - Fixed fixed-30-sample starvation (`min_side = min(30, max(6, int(len(df_vs) * 0.03)))`), unlocking valid `BUY`/`SELL` calibration on smaller `1d` / `4h` horizons (`355`–`449` directional calls instead of falling back to 100% unselective prediction).
3. **New Predictive Analytical Methods (`intelligence/market_experts.py`):**
   - **Markov Regime-Transition Estimator:** Bayesian-smoothed `P(UP | regime_v2, prev_bar_dir)` learned strictly on `TRAIN`.
   - **Conditional Quantile Return Regression (`Q20`, `Q50`, `Q80`):** Generates expected movement magnitude (`bps`), interquartile uncertainty width, and upside/downside skew probability.
   - **Train-Only Dynamic Feature Selector:** Prunes low-gain noise dimensions (`105–121 → 62` top informative features) using strictly `TRAIN` + `VAL_FIT` early stopping before neural sequence construction.
   - **Stage-2 Magnitude-Weighted Directional Head:** Weights training samples cleanly by `|return| / NATR`, prioritizing structural regime shifts over zero-drift micro-noise.
4. **Desktop UI & Orchestrator Telemetry Integration:**
   - Updated `AutonomousEvolutionEngine.get_telemetry()` with `"mi_v2"`.
   - Added **Separated Market x Horizon V4 Intelligence Matrix** widget table (`self.table_mi_units` & `self.lbl_mi_summary`) inside Desktop Tab 6 Subtab **`7. 90% Accuracy Evolution`**.
