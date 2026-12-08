"""Shadow Mode Evaluator for DualMind Qualitative Critiques (Phase 3B).

Compares quantitative JARVIS-only baseline outcomes against shadow DualMind advisory critiques
to measure risk reduction, false-positive filtering, and alpha drag without executing
live overrides.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from typing import Any

from bridge.schemas import CritiqueRecommendationEnum, SignalActionEnum

logger = logging.getLogger("jarvis.learning.critique_shadow_evaluator")


@dataclass
class ShadowEvaluationSummary:
    """Comprehensive performance report comparing Baseline vs Shadow Hybrid."""

    total_records: int
    baseline_trades_taken: int
    baseline_wins: int
    baseline_losses: int
    baseline_win_rate_pct: float
    baseline_gross_profit: float
    baseline_gross_loss: float
    baseline_profit_factor: float
    baseline_net_pnl: float

    # DualMind Qualitative Distribution
    critique_support_count: int
    critique_challenge_count: int
    critique_insufficient_count: int
    advisory_veto_count: int
    advisory_downscale_count: int

    # Veto Analysis & Alpha Drag
    true_vetoes_avoided_loss: int
    erroneous_vetoes_missed_win: int
    false_positive_reduction_pct: float
    alpha_drag_rate_pct: float
    losses_avoided_amount: float
    gains_missed_amount: float
    veto_efficacy_ratio: float

    # Theoretical Hybrid Performance
    shadow_trades_taken: int
    shadow_wins: int
    shadow_losses: int
    shadow_win_rate_pct: float
    shadow_net_pnl: float
    shadow_profit_factor: float
    delta_win_rate_pct: float
    delta_profit_factor: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class CritiqueShadowEvaluator:
    """Evaluates shadow critique logs against market outcomes."""

    def evaluate_records(
        self,
        records: list[dict[str, Any]],
    ) -> ShadowEvaluationSummary:
        """Analyze a list of persisted critique records that have resolved outcomes."""
        total = len(records)
        b_wins = 0
        b_losses = 0
        b_profit = 0.0
        b_loss = 0.0

        support_cnt = 0
        challenge_cnt = 0
        insufficient_cnt = 0
        veto_cnt = 0
        downscale_cnt = 0

        true_vetoes = 0
        erroneous_vetoes = 0
        losses_avoided = 0.0
        gains_missed = 0.0

        s_wins = 0
        s_losses = 0
        s_profit = 0.0
        s_loss = 0.0

        for r in records:
            verdict = r.get("evaluation_verdict") or {}
            adv_verdict = verdict.get("advisory_verdict", "ADVISORY_CONFIRMED")
            adv_sizing = float(verdict.get("advisory_sizing_multiplier", 1.0))
            rec_str = str(verdict.get("recommendation", "SUPPORT"))

            if rec_str == CritiqueRecommendationEnum.SUPPORT.value:
                support_cnt += 1
            elif rec_str == CritiqueRecommendationEnum.CHALLENGE.value:
                challenge_cnt += 1
            else:
                insufficient_cnt += 1

            is_veto = adv_verdict == "ADVISORY_VETO" or adv_sizing <= 0.0
            is_downscale = adv_verdict == "ADVISORY_DOWNSCALE"

            if is_veto:
                veto_cnt += 1
            elif is_downscale:
                downscale_cnt += 1

            outcome = r.get("subsequent_outcome") or {}
            if not outcome:
                continue

            realized_pnl = float(outcome.get("realized_pnl", 0.0))
            is_win = realized_pnl > 0.0

            # Baseline accounting (JARVIS took the trade)
            if is_win:
                b_wins += 1
                b_profit += realized_pnl
            else:
                b_losses += 1
                b_loss += abs(realized_pnl)

            # Shadow Hybrid accounting
            if is_veto:
                if is_win:
                    # Erroneous veto: missed out on a winning trade
                    erroneous_vetoes += 1
                    gains_missed += realized_pnl
                else:
                    # True veto: saved capital from a losing trade
                    true_vetoes += 1
                    losses_avoided += abs(realized_pnl)
            else:
                # Hybrid took the trade, potentially with downscaled sizing
                effective_pnl = realized_pnl * adv_sizing
                if effective_pnl > 0.0:
                    s_wins += 1
                    s_profit += effective_pnl
                elif effective_pnl < 0.0:
                    s_losses += 1
                    s_loss += abs(effective_pnl)

        b_trades = b_wins + b_losses
        b_wr = (b_wins / b_trades * 100.0) if b_trades > 0 else 0.0
        b_pf = (b_profit / b_loss) if b_loss > 0 else (99.0 if b_profit > 0 else 1.0)
        b_net = b_profit - b_loss

        s_trades = s_wins + s_losses
        s_wr = (s_wins / s_trades * 100.0) if s_trades > 0 else 0.0
        s_pf = (s_profit / s_loss) if s_loss > 0 else (99.0 if s_profit > 0 else 1.0)
        s_net = s_profit - s_loss

        fp_red = (true_vetoes / b_losses * 100.0) if b_losses > 0 else 0.0
        alpha_drag = (erroneous_vetoes / b_wins * 100.0) if b_wins > 0 else 0.0
        efficacy_ratio = (losses_avoided / gains_missed) if gains_missed > 0 else (losses_avoided if losses_avoided > 0 else 1.0)

        return ShadowEvaluationSummary(
            total_records=total,
            baseline_trades_taken=b_trades,
            baseline_wins=b_wins,
            baseline_losses=b_losses,
            baseline_win_rate_pct=round(b_wr, 2),
            baseline_gross_profit=round(b_profit, 2),
            baseline_gross_loss=round(b_loss, 2),
            baseline_profit_factor=round(b_pf, 2),
            baseline_net_pnl=round(b_net, 2),
            critique_support_count=support_cnt,
            critique_challenge_count=challenge_cnt,
            critique_insufficient_count=insufficient_cnt,
            advisory_veto_count=veto_cnt,
            advisory_downscale_count=downscale_cnt,
            true_vetoes_avoided_loss=true_vetoes,
            erroneous_vetoes_missed_win=erroneous_vetoes,
            false_positive_reduction_pct=round(fp_red, 2),
            alpha_drag_rate_pct=round(alpha_drag, 2),
            losses_avoided_amount=round(losses_avoided, 2),
            gains_missed_amount=round(gains_missed, 2),
            veto_efficacy_ratio=round(efficacy_ratio, 2),
            shadow_trades_taken=s_trades,
            shadow_wins=s_wins,
            shadow_losses=s_losses,
            shadow_win_rate_pct=round(s_wr, 2),
            shadow_net_pnl=round(s_net, 2),
            shadow_profit_factor=round(s_pf, 2),
            delta_win_rate_pct=round(s_wr - b_wr, 2),
            delta_profit_factor=round(s_pf - b_pf, 2),
        )
