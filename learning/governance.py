"""Trading Intelligence Platform - Model Governance & Promotion Engine.

Enforces strict, objective promotion gates for controlled self-learning.
Models are NEVER deployed directly into production without untouched out-of-sample validation.
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Any

import pandas as pd
from pydantic import BaseModel, Field

from backtesting.engine import BacktestEngine
from core.database import get_db_session
from core.logging import get_logger
from data.storage.models import ModelPromotionModel
from models.base import BasePredictorModel

logger = get_logger(__name__)


class PromotionStatus(str, Enum):
    PROMOTED = "PROMOTED"
    REJECTED = "REJECTED"


class PromotionVerdict(BaseModel):
    """Auditable promotion decision ledger entry."""

    candidate_model_id: str
    production_model_id: str | None = None
    status: PromotionStatus
    approved_by: str = "AutomatedGovernanceEngine"
    reason: str
    candidate_metrics: dict[str, float]
    production_metrics: dict[str, float] = Field(default_factory=dict)
    gate_checks: dict[str, bool] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ModelGovernor:
    """Enforces rigorous, objective qualification criteria before promoting any model to production."""

    def __init__(
        self,
        min_oos_sharpe: float = 1.0,
        min_oos_win_rate: float = 50.0,
        max_oos_drawdown: float = 15.0,
        sharpe_improvement_margin: float = 0.10,
        min_sample_size: int = 30,
        min_trades: int = 1,
        session_factory: Any | None = None,
        allow_promotion: bool = False,
    ) -> None:
        self.min_oos_sharpe = min_oos_sharpe
        self.min_oos_win_rate = min_oos_win_rate
        self.max_oos_drawdown = max_oos_drawdown
        self.sharpe_improvement_margin = sharpe_improvement_margin
        self.min_sample_size = min_sample_size
        self.min_trades = min_trades
        self._session_factory = session_factory or get_db_session
        self.allow_promotion = bool(allow_promotion)

    def evaluate_candidate(
        self,
        candidate_model: BasePredictorModel,
        oos_df: pd.DataFrame,
        production_model: BasePredictorModel | None = None,
        human_approved: bool = False,
        approved_by: str = "AutomatedGovernanceEngine",
    ) -> PromotionVerdict:
        """Run untouched out-of-sample evaluation and determine if candidate meets promotion criteria."""
        n_samples = len(oos_df) if isinstance(oos_df, pd.DataFrame) else 0
        gate_sample_size = n_samples >= self.min_sample_size

        # Check candidate validity and fitted status
        is_candidate_valid = candidate_model is not None and hasattr(candidate_model, "metadata")
        is_fitted = bool(getattr(candidate_model, "is_fitted", False)) if is_candidate_valid else False

        # Check for unverified 95% accuracy claim in candidate metadata
        gate_accuracy_claim = True
        if is_candidate_valid and candidate_model.metadata:
            meta_metrics = candidate_model.metadata.metrics or {}
            claimed_acc = float(meta_metrics.get("accuracy", 0.0) or meta_metrics.get("validation_accuracy", 0.0))
            if claimed_acc >= 0.95 or claimed_acc >= 95.0:
                validated_lower = float(meta_metrics.get("wilson_ci_lower_95", 0.0))
                if validated_lower < 0.95:
                    gate_accuracy_claim = False

        candidate_model_id = candidate_model.metadata.model_id if is_candidate_valid else "UNKNOWN_CANDIDATE"
        engine = BacktestEngine(initial_capital=100000.0)

        # Run candidate on untouched out-of-sample dataset if valid and sample size met
        gate_tested = is_fitted
        cand_m = None
        candidate_metrics: dict[str, float] = {}

        if is_fitted and gate_sample_size and n_samples >= 20:
            try:
                candidate_backtest = engine.run(oos_df, ml_model=candidate_model)
                cand_m = candidate_backtest["metrics"]
                ml_status = candidate_backtest.get("ml_prediction_status", "UNKNOWN")
                if ml_status != "USED":
                    gate_tested = False
            except Exception as exc:
                logger.error("Candidate backtest execution failed", error=str(exc))
                gate_tested = False
        else:
            gate_tested = False

        if cand_m is not None:
            candidate_metrics = {
                "sharpe": cand_m.sharpe_ratio,
                "win_rate": cand_m.win_rate,
                "max_drawdown": cand_m.max_drawdown_pct,
                "profit_factor": cand_m.profit_factor,
                "expectancy": cand_m.expectancy_dollars,
                "total_return_pct": cand_m.total_return_pct,
                "total_trades": float(cand_m.total_trades),
            }
            gate_sharpe = cand_m.sharpe_ratio >= self.min_oos_sharpe
            gate_winrate = cand_m.win_rate >= self.min_oos_win_rate
            gate_drawdown = cand_m.max_drawdown_pct <= self.max_oos_drawdown
            gate_trades = cand_m.total_trades >= self.min_trades
        else:
            candidate_metrics = {
                "sharpe": 0.0,
                "win_rate": 0.0,
                "max_drawdown": 100.0,
                "profit_factor": 0.0,
                "expectancy": 0.0,
                "total_return_pct": 0.0,
                "total_trades": 0.0,
            }
            gate_sharpe = False
            gate_winrate = False
            gate_drawdown = False
            gate_trades = False

        prod_metrics: dict[str, float] = {}
        gate_beat_prod = True

        # Gate 2: Relative checks against active production model (if exists)
        if production_model is not None and getattr(production_model, "is_fitted", False) and gate_sample_size:
            try:
                prod_backtest = engine.run(oos_df, ml_model=production_model)
                prod_m = prod_backtest["metrics"]
                prod_metrics = {
                    "sharpe": prod_m.sharpe_ratio,
                    "win_rate": prod_m.win_rate,
                    "max_drawdown": prod_m.max_drawdown_pct,
                    "profit_factor": prod_m.profit_factor,
                    "total_trades": float(prod_m.total_trades),
                }
                if cand_m is not None:
                    gate_beat_prod = cand_m.sharpe_ratio >= (prod_m.sharpe_ratio + self.sharpe_improvement_margin)
                else:
                    gate_beat_prod = False
            except Exception as exc:
                logger.error("Production model backtest execution failed", error=str(exc))
                gate_beat_prod = False
        else:
            gate_beat_prod = True

        gate_checks = {
            "candidate_tested": gate_tested,
            "min_sample_size": gate_sample_size,
            "min_trades": gate_trades,
            "min_sharpe": gate_sharpe,
            "min_win_rate": gate_winrate,
            "max_drawdown": gate_drawdown,
            "beat_production_sharpe": gate_beat_prod,
            "verified_accuracy_claim": gate_accuracy_claim,
            "promotion_enabled": self.allow_promotion,
            "human_approved": bool(human_approved),
        }

        quality_gates_passed = (
            gate_tested
            and gate_sample_size
            and gate_trades
            and gate_sharpe
            and gate_winrate
            and gate_drawdown
            and gate_beat_prod
            and gate_accuracy_claim
        )
        all_passed = quality_gates_passed and self.allow_promotion and bool(human_approved)

        if all_passed:
            status = PromotionStatus.PROMOTED
            reason = (
                f"Candidate {candidate_model_id} satisfied all promotion gates and received human approval "
                f"(Sharpe: {cand_m.sharpe_ratio:.2f} >= {self.min_oos_sharpe:.2f}, WR: {cand_m.win_rate:.1f}%, DD: {cand_m.max_drawdown_pct:.1f}%)."
            )
            if is_candidate_valid:
                candidate_model.metadata.is_production_ready = True
            logger.info("MODEL PROMOTION APPROVED", model_id=candidate_model_id, reason=reason)
        else:
            status = PromotionStatus.REJECTED
            if is_candidate_valid:
                candidate_model.metadata.is_production_ready = False
            failed_gates = [k for k, v in gate_checks.items() if not v]
            if quality_gates_passed and not self.allow_promotion:
                reason = "Candidate passed retrospective quality gates, but automated model promotion is disabled by platform policy."
            elif quality_gates_passed and not human_approved:
                reason = "Candidate passed quality gates, but mandatory human governance approval is missing."
            else:
                failure_details = []
                for k in failed_gates:
                    if k == "candidate_tested":
                        failure_details.append("Untested or unfitted candidate model")
                    elif k == "min_sample_size":
                        failure_details.append(f"Insufficient sample size ({n_samples} < {self.min_sample_size})")
                    elif k == "min_trades":
                        failure_details.append(f"Insufficient trade execution activity (trades < {self.min_trades})")
                    elif k == "min_sharpe":
                        failure_details.append(f"Sharpe ratio below hurdle ({cand_m.sharpe_ratio:.2f} < {self.min_oos_sharpe:.2f})" if cand_m else "Sharpe ratio uncomputed")
                    elif k == "min_win_rate":
                        failure_details.append(f"Win rate below hurdle ({cand_m.win_rate:.1f}% < {self.min_oos_win_rate:.1f}%)" if cand_m else "Win rate uncomputed")
                    elif k == "max_drawdown":
                        failure_details.append(f"Max drawdown exceeds limit ({cand_m.max_drawdown_pct:.1f}% > {self.max_oos_drawdown:.1f}%)" if cand_m else "Drawdown uncomputed")
                    elif k == "beat_production_sharpe":
                        failure_details.append("Failed to outperform production champion Sharpe margin")
                    elif k == "verified_accuracy_claim":
                        failure_details.append("Unverified 95% accuracy claim without validated out-of-sample evidence")
                    elif k == "promotion_enabled":
                        failure_details.append("Automated promotion disabled by platform policy")
                    elif k == "human_approved":
                        failure_details.append("Mandatory human supervisor approval missing")
                    else:
                        failure_details.append(k)
                reason = f"Candidate failed promotion quality gates: {'; '.join(failure_details)}"
            logger.warning("MODEL PROMOTION REJECTED", model_id=candidate_model_id, reason=reason)

        return PromotionVerdict(
            candidate_model_id=candidate_model_id,
            production_model_id=production_model.metadata.model_id if production_model and hasattr(production_model, "metadata") else None,
            status=status,
            approved_by=approved_by if all_passed else "AutomatedGovernanceEngine",
            reason=reason,
            candidate_metrics=candidate_metrics,
            production_metrics=prod_metrics,
            gate_checks=gate_checks,
        )

    async def record_verdict_in_db(self, verdict: PromotionVerdict) -> int | None:
        """Record model promotion verdict in SQL audit ledger."""
        try:
            async with self._session_factory() as session:
                record = ModelPromotionModel(
                    model_id=verdict.candidate_model_id,
                    from_status="CANDIDATE",
                    to_status="PRODUCTION" if verdict.status == PromotionStatus.PROMOTED else "REJECTED",
                    approved_by=verdict.approved_by,
                    reason=verdict.reason,
                    metrics_snapshot={
                        "candidate": verdict.candidate_metrics,
                        "production": verdict.production_metrics,
                        "gate_checks": verdict.gate_checks,
                    },
                )
                session.add(record)
                await session.commit()
                return record.id
        except Exception as exc:
            logger.error("Failed to record model promotion in database", error=str(exc))
            return None
