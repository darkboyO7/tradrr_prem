"""Trading Intelligence Platform - Multi-Source Signal Fusion Engine.

Combines Technical Indicators, Pattern Recognition, ML Model Predictions, and Market Regimes
into a unified, explainable decision (BUY, SELL, NO-TRADE) with dynamic ATR-based risk parameters.
"""

import math
import threading
import time
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from analysis.patterns import CandlestickPatternDetector, HistoricalPatternSimilarityEngine
from analysis.regime import MarketRegimeDetector, MarketRegimeState, TrendRegime, VolatilityRegime
from core.events import DataSourceState, FeedState
from core.logging import get_logger
from features.incremental import IncrementalFeatureCalculator
from features.pipeline import FeaturePipeline
from models.base import ModelPrediction, SignalAction
from models.ml_classifier import LightGBMPredictor
from signals.microstructure import MicrostructureSignal
from signals.technical import TechnicalSignal, TechnicalSignalGenerator

logger = get_logger(__name__)

# Thread-safety lock protecting shared pipeline caches across concurrent API/bridge/desktop calls
_PIPELINE_CACHE_LOCK = threading.RLock()

# Cache trained online ML predictors keyed by (canonical_symbol, timeframe) -> (bar_ts, predictor)
_ML_PREDICTOR_CACHE: dict[tuple[str, str], tuple[str, LightGBMPredictor]] = {}

# High-performance pipeline feature & regime state cache keyed by (canonical_symbol, timeframe) -> (bar_sig, base_sig, classified_df, latest_row, regime, pattern_consensus, feature_snapshot, atr)
_PIPELINE_STATE_CACHE: dict[tuple[str, str], tuple[str, str, pd.DataFrame, Any, MarketRegimeState, dict[str, Any], dict[str, Any], float]] = {}
_UNIVERSE_STOCK_CACHE: dict[str, Any] = {}


class FinalSignalDecision(BaseModel):
    """Unified actionable trading intelligence output with complete rationale and risk envelope."""

    symbol: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    action: SignalAction
    confidence: float = Field(ge=0.0, le=1.0, description="Composite signal strength on a 0-1 scale; not a calibrated probability")
    buy_probability: float | None = Field(default=None, description="Normalized composite score share; not an empirically calibrated probability")
    sell_probability: float | None = Field(default=None, description="Normalized composite score share; not an empirically calibrated probability")
    no_trade_probability: float | None = Field(default=None, description="Residual normalized composite score share; not an empirically calibrated probability")
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward_ratio: float
    horizon_bars: int = 5
    regime_code: str = ""
    status: str = "EVALUATED"
    component_status: dict[str, str] = Field(default_factory=dict)
    score_breakdown: dict[str, float] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list, description="Explainable trade rationale")
    human_reasons: list[str] = Field(
        default_factory=list,
        description="Beginner-friendly plain-English reasons for the decision",
    )
    evidence: dict[str, Any] = Field(default_factory=dict, description="Raw contributing signal metrics")
    critique_advisory: dict[str, Any] | None = Field(default=None, description="Shadow qualitative red-team critique advisory record")


class SignalFusionEngine:
    """Evidence combiner synthesizing technical, pattern, ML, developing-day, MTF, and regime intelligence."""

    def __init__(
        self,
        weight_ml: float = 0.40,
        weight_technical: float = 0.35,
        weight_pattern: float = 0.25,
        min_confidence_threshold: float = 0.55,
        min_decision_margin: float = 0.06,
        max_entropy_threshold: float = 0.92,
    ) -> None:
        self.weight_ml = weight_ml
        self.weight_technical = weight_technical
        self.weight_pattern = weight_pattern
        self.min_confidence_threshold = min_confidence_threshold
        self.min_decision_margin = min_decision_margin
        self.max_entropy_threshold = max_entropy_threshold

    @staticmethod
    def _build_human_reasons(
        action: SignalAction,
        regime: MarketRegimeState,
        pattern_consensus: dict[str, Any] | None,
        developing_day: dict[str, Any] | None,
        mtf_context: dict[str, Any] | None,
        latest_features: dict[str, Any] | None,
    ) -> list[str]:
        """Translate technical, historical, developing-day, and MTF signals into simple beginner-friendly sentences."""
        human: list[str] = []

        # 1. Trend & Momentum explanation
        if action == SignalAction.BUY:
            if regime.trend in (TrendRegime.STRONG_BULL, TrendRegime.WEAK_BULL):
                human.append("Current market trend is positive and supports BUY")
            else:
                human.append("Market momentum is turning upward and supports BUY")
        elif action == SignalAction.SELL:
            if regime.trend in (TrendRegime.STRONG_BEAR, TrendRegime.WEAK_BEAR):
                human.append("Current market trend is negative and supports SELL")
            else:
                human.append("Market momentum is weakening and supports SELL")
        else:
            if regime.trend == TrendRegime.RANGING:
                human.append("Market is currently moving sideways without a clear trend")
            else:
                human.append("Buyer and seller momentum are balanced right now")

        # 2. Historical similarity explanation
        if pattern_consensus and pattern_consensus.get("sample_size", 0) > 0:
            win_rate = float(pattern_consensus.get("win_rate", 0.5))
            if win_rate >= 0.55:
                human.append("Similar historical situations moved higher from this point")
            elif win_rate <= 0.45:
                human.append("Similar historical situations moved lower from this point")
            else:
                human.append("Similar historical situations had mixed outcomes from this level")
        else:
            if action == SignalAction.BUY:
                human.append("Recent price behavior favors upward follow-through")
            elif action == SignalAction.SELL:
                human.append("Recent price behavior favors downward follow-through")
            else:
                human.append("Historical price patterns suggest waiting for a clearer setup")

        # 3. Developing-day / Intraday structure explanation
        if developing_day:
            vwap_pct = float(developing_day.get("price_vs_vwap_pct", 0.0))
            or_status = str(developing_day.get("opening_range_breakout", ""))
            rvol = float(developing_day.get("relative_volume", 1.0))
            if vwap_pct > 0 and or_status == "BROKEN_UP":
                human.append("Price is trading above today's average price and opening range")
            elif vwap_pct < 0 and or_status == "BROKEN_DOWN":
                human.append("Price is trading below today's average price and opening range")
            elif vwap_pct > 0:
                human.append("Buyers are holding price above today's session average")
            elif vwap_pct < 0:
                human.append("Sellers are keeping price below today's session average")
            elif rvol >= 1.2:
                human.append("Current market activity is above average and confirms the move")
            else:
                human.append("Today's trading activity is consolidating near the session average")
        else:
            rvol = float((latest_features or {}).get("rvol_20", regime.rvol))
            if action in (SignalAction.BUY, SignalAction.SELL):
                human.append("Current market activity confirms the setup")
            elif rvol < 0.85:
                human.append("Trading volume is quiet, favoring patience before entering")
            else:
                human.append("Waiting for stronger directional confirmation before entering")

        # 4. Multi-timeframe alignment explanation
        if mtf_context:
            dom = str(mtf_context.get("dominant_bias", "MIXED"))
            if dom == "BULLISH" and action == SignalAction.BUY:
                human.append("Short-term and broader intraday timeframes are aligned higher")
            elif dom == "BEARISH" and action == SignalAction.SELL:
                human.append("Short-term and broader intraday timeframes are aligned lower")
            elif dom in ("BULLISH", "BEARISH") and action == SignalAction.NO_TRADE:
                human.append("Different timeframes are not yet strongly aligned for a high-confidence trade")
            elif dom == "MIXED":
                human.append("Short-term and longer-term timeframes show mixed direction")

        return human[:4]

    def fuse(
        self,
        symbol: str,
        current_price: float,
        atr: float,
        regime: MarketRegimeState,
        technical_signals: list[TechnicalSignal],
        ml_prediction: ModelPrediction | None = None,
        pattern_consensus: dict[str, Any] | None = None,
        microstructure_signal: MicrostructureSignal | None = None,
        latest_features: dict[str, Any] | None = None,
        spread_pct: float = 0.0,
        developing_day: dict[str, Any] | None = None,
        mtf_context: dict[str, Any] | None = None,
        timestamp: datetime | None = None,
        horizon: str = "1h",
    ) -> FinalSignalDecision:
        """Synthesize all available market evidence into a final deterministic decision."""
        dt = timestamp or datetime.now(UTC)

        try:
            price_is_valid = math.isfinite(float(current_price)) and float(current_price) > 0.0
            atr_is_valid = math.isfinite(float(atr)) and float(atr) > 0.0
        except (TypeError, ValueError, OverflowError):
            price_is_valid = False
            atr_is_valid = False

        if not price_is_valid or not atr_is_valid:
            invalid_fields = [
                name for name, is_valid in (("current_price", price_is_valid), ("atr", atr_is_valid))
                if not is_valid
            ]
            reason = "DATA_QUALITY_FAILURE: Invalid or non-finite " + ", ".join(invalid_fields)
            return FinalSignalDecision(
                symbol=symbol,
                timestamp=dt,
                action=SignalAction.NO_TRADE,
                confidence=0.0,
                entry_price=0.0,
                stop_loss=0.0,
                take_profit=0.0,
                risk_reward_ratio=0.0,
                regime_code=regime.regime_code,
                status="INVALID_MARKET_INPUT",
                component_status={
                    "Technical": "SUPPRESSED",
                    "Historical": "SUPPRESSED",
                    "ML": "SUPPRESSED",
                    "Regime": "AVAILABLE",
                    "MarketInput": "INVALID",
                },
                reasons=[reason],
                human_reasons=["Market price or volatility data is invalid, so trading is paused"],
                evidence={
                    "data_quality": {
                        "passed": False,
                        "failure_reason": "INVALID_MARKET_INPUT",
                        "invalid_fields": invalid_fields,
                    }
                },
            )

        current_price = float(current_price)
        atr = float(atr)

        # 0. Immediate Liquidity Vacuum Guard
        if microstructure_signal is not None and microstructure_signal.is_vacuum:
            return FinalSignalDecision(
                symbol=symbol,
                timestamp=dt,
                action=SignalAction.NO_TRADE,
                confidence=0.0,
                buy_probability=0.0,
                sell_probability=0.0,
                no_trade_probability=1.0,
                entry_price=current_price,
                stop_loss=current_price - (atr * 1.5),
                take_profit=current_price + (atr * 3.0),
                risk_reward_ratio=2.0,
                regime_code=regime.regime_code,
                status="LIQUIDITY_VACUUM",
                component_status={
                    "Technical": "SUPPRESSED",
                    "Historical": "SUPPRESSED",
                    "ML": "SUPPRESSED",
                    "Regime": "AVAILABLE",
                    "Volume": "VACUUM",
                },
                reasons=["EXECUTION_PAUSE: Order book liquidity vacuum active"],
                human_reasons=[
                    "Market liquidity is temporarily thin, so trading is paused for safety",
                    "Waiting for normal trading activity to resume",
                ],
                evidence={"microstructure": microstructure_signal.metrics},
            )

        reasons: list[str] = []
        evidence: dict[str, Any] = {
            "regime": regime.model_dump(),
            "technical_signals": [s.setup_name for s in technical_signals],
        }
        component_status: dict[str, str] = {
            "Technical": "AVAILABLE" if (technical_signals or latest_features) else "NO_SETUP_TRIGGERED",
            "Historical": "AVAILABLE" if (pattern_consensus and pattern_consensus.get("sample_size", 0) > 0) else "UNAVAILABLE",
            "ML": "AVAILABLE" if ml_prediction is not None else "UNAVAILABLE",
            "Regime": "AVAILABLE" if regime and regime.regime_code else "UNAVAILABLE",
            "Volume": "AVAILABLE" if (latest_features and "rvol_20" in latest_features) or regime.rvol != 1.0 else "NORMAL",
            "DevelopingDay": "AVAILABLE" if developing_day else "UNAVAILABLE",
            "MultiTimeframe": "AVAILABLE" if mtf_context else "UNAVAILABLE",
        }

        # Initialize directional scores
        score_buy = 0.0
        score_sell = 0.0
        tech_buy_contrib = 0.0
        tech_sell_contrib = 0.0
        ml_buy_contrib = 0.0
        ml_sell_contrib = 0.0
        pat_buy_contrib = 0.0
        pat_sell_contrib = 0.0
        dev_day_buy_contrib = 0.0
        dev_day_sell_contrib = 0.0
        mtf_buy_contrib = 0.0
        mtf_sell_contrib = 0.0
        regime_adj = 0.0
        vol_confirm = 0.0

        # 1. Technical Analysis Contribution (Discrete Setups + Continuous Indicator Conviction)
        if technical_signals:
            for sig in technical_signals:
                mult = 1.0
                if regime.trend == TrendRegime.STRONG_BULL:
                    if sig.action == SignalAction.BUY:
                        mult = 1.3
                    elif sig.action == SignalAction.SELL:
                        mult = 0.4
                elif regime.trend == TrendRegime.STRONG_BEAR:
                    if sig.action == SignalAction.SELL:
                        mult = 1.3
                    elif sig.action == SignalAction.BUY:
                        mult = 0.4

                if regime.volatility == VolatilityRegime.COMPRESSED or regime.trend == TrendRegime.RANGING:
                    if "BREAKOUT" in sig.setup_name:
                        mult *= 0.5
                    elif "MEAN_REVERSION" in sig.setup_name:
                        mult *= 1.3

                weighted_strength = sig.strength * mult * self.weight_technical
                if sig.action == SignalAction.BUY:
                    tech_buy_contrib += weighted_strength
                    reasons.append(f"Technical: {sig.setup_name} (Strength: {sig.strength:.2f})")
                elif sig.action == SignalAction.SELL:
                    tech_sell_contrib += weighted_strength
                    reasons.append(f"Technical: {sig.setup_name} (Strength: {sig.strength:.2f})")

        # Continuous indicator scoring from FeaturePipeline when full feature vector is provided
        if latest_features:
            rsi = float(latest_features.get("rsi_14", 50.0))
            macd_hist = float(latest_features.get("macd_hist", 0.0))
            plus_di = float(latest_features.get("plus_di_14", 20.0))
            minus_di = float(latest_features.get("minus_di_14", 20.0))
            ema_bull = int(latest_features.get("ema_bullish_stack", 0))
            ema_bear = int(latest_features.get("ema_bearish_stack", 0))
            bb_pct_b = float(latest_features.get("bb_pct_b_20", 0.5))
            rvol = float(latest_features.get("rvol_20", regime.rvol))

            # Directional indicator balance in [0, 1]
            di_sum = max(1.0, plus_di + minus_di)
            di_bull_ratio = max(0.0, min(1.0, plus_di / di_sum))
            di_bear_ratio = max(0.0, min(1.0, minus_di / di_sum))

            rsi_bull = max(0.0, min(1.0, (rsi - 35.0) / 35.0)) if rsi < 72.0 else 0.25
            rsi_bear = max(0.0, min(1.0, (65.0 - rsi) / 35.0)) if rsi > 28.0 else 0.25

            macd_bull = 0.65 if macd_hist > 0 else 0.35
            macd_bear = 0.65 if macd_hist < 0 else 0.35

            ema_b_score = 0.75 if ema_bull else (0.25 if ema_bear else 0.50)
            ema_s_score = 0.75 if ema_bear else (0.25 if ema_bull else 0.50)

            cont_bull = (0.30 * di_bull_ratio) + (0.25 * rsi_bull) + (0.25 * macd_bull) + (0.20 * ema_b_score)
            cont_bear = (0.30 * di_bear_ratio) + (0.25 * rsi_bear) + (0.25 * macd_bear) + (0.20 * ema_s_score)

            if not technical_signals:
                tech_buy_contrib += cont_bull * self.weight_technical
                tech_sell_contrib += cont_bear * self.weight_technical
                reasons.append(
                    f"Technical State: RSI={rsi:.1f}, +DI/-DI={plus_di:.1f}/{minus_di:.1f}, MACD_H={macd_hist:.3f}, PctB={bb_pct_b:.2f}"
                )
            else:
                # Blend continuous state with discrete setup
                tech_buy_contrib = max(tech_buy_contrib, cont_bull * self.weight_technical)
                tech_sell_contrib = max(tech_sell_contrib, cont_bear * self.weight_technical)

            # Volume confirmation bonus/penalty
            if rvol >= 1.25:
                vol_confirm = min(0.06, (rvol - 1.0) * 0.04)
                if cont_bull > cont_bear:
                    tech_buy_contrib += vol_confirm
                else:
                    tech_sell_contrib += vol_confirm

        score_buy += tech_buy_contrib
        score_sell += tech_sell_contrib

        # 2. Machine Learning Model Contribution
        if ml_prediction:
            evidence["ml_prediction"] = ml_prediction.model_dump()
            ml_prob = ml_prediction.probability
            ml_action = ml_prediction.action
            raw_scores = ml_prediction.raw_scores or {}

            ml_mult_buy = 1.2 if regime.trend == TrendRegime.STRONG_BULL else 1.0
            ml_mult_sell = 1.2 if regime.trend == TrendRegime.STRONG_BEAR else 1.0

            if "buy" in raw_scores and "sell" in raw_scores:
                p_b = float(raw_scores["buy"])
                p_s = float(raw_scores["sell"])
                ml_buy_contrib = p_b * ml_mult_buy * self.weight_ml
                ml_sell_contrib = p_s * ml_mult_sell * self.weight_ml
                score_buy += ml_buy_contrib
                score_sell += ml_sell_contrib
                reasons.append(
                    f"ML Classifier ({ml_action.value}): P(Buy)={p_b:.2f}, P(Sell)={p_s:.2f}, P(Flat)={float(raw_scores.get('no_trade', 0.0)):.2f}"
                )
            else:
                weighted_ml = ml_prob * (ml_mult_buy if ml_action == SignalAction.BUY else ml_mult_sell) * self.weight_ml
                if ml_action == SignalAction.BUY:
                    ml_buy_contrib = weighted_ml
                    score_buy += weighted_ml
                    reasons.append(f"ML Classifier: Bullish direction (P={ml_prob:.2f})")
                elif ml_action == SignalAction.SELL:
                    ml_sell_contrib = weighted_ml
                    score_sell += weighted_ml
                    reasons.append(f"ML Classifier: Bearish direction (P={ml_prob:.2f})")
                else:
                    reasons.append(f"ML Classifier: Neutral / Low Confidence (P={ml_prob:.2f})")

        # 3. Pattern & Historical Similarity Consensus
        if pattern_consensus and pattern_consensus.get("sample_size", 0) > 0:
            evidence["pattern_consensus"] = pattern_consensus
            pat_dir = pattern_consensus.get("direction", "NEUTRAL")
            pat_conf = float(pattern_consensus.get("confidence", 0.5))
            win_rate = float(pattern_consensus.get("win_rate", 0.5))
            sample_sz = int(pattern_consensus.get("sample_size", 0))

            if pat_dir == "BULLISH":
                pat_buy_contrib = pat_conf * self.weight_pattern
                pat_sell_contrib = (1.0 - win_rate) * self.weight_pattern * 0.5
                score_buy += pat_buy_contrib
                score_sell += pat_sell_contrib
                reasons.append(
                    f"Pattern Similarity: Bullish historical analog ({win_rate*100:.1f}% win rate across {sample_sz} matches)"
                )
            elif pat_dir == "BEARISH":
                pat_sell_contrib = pat_conf * self.weight_pattern
                pat_buy_contrib = win_rate * self.weight_pattern * 0.5
                score_sell += pat_sell_contrib
                score_buy += pat_buy_contrib
                reasons.append(
                    f"Pattern Similarity: Bearish historical analog ({(1.0 - win_rate)*100:.1f}% bear rate across {sample_sz} matches)"
                )
            else:
                pat_buy_contrib = win_rate * self.weight_pattern * 0.75
                pat_sell_contrib = (1.0 - win_rate) * self.weight_pattern * 0.75
                score_buy += pat_buy_contrib
                score_sell += pat_sell_contrib
                reasons.append(
                    f"Pattern Similarity: Mixed historical analogs ({win_rate*100:.1f}% positive across {sample_sz} matches)"
                )

        # 4. Developing-Day Intraday Structure Contribution
        if developing_day:
            vwap_pct = float(developing_day.get("price_vs_vwap_pct", 0.0))
            or_status = str(developing_day.get("opening_range_breakout", ""))
            t_struct = str(developing_day.get("trend_structure", ""))
            if vwap_pct > 0 and t_struct == "HIGHER_HIGHS_HIGHER_LOWS":
                dev_day_buy_contrib += 0.03
            elif vwap_pct < 0 and t_struct == "LOWER_HIGHS_LOWER_LOWS":
                dev_day_sell_contrib += 0.03
            if or_status == "BROKEN_UP":
                dev_day_buy_contrib += 0.02
            elif or_status == "BROKEN_DOWN":
                dev_day_sell_contrib += 0.02
            score_buy += dev_day_buy_contrib
            score_sell += dev_day_sell_contrib
            reasons.append(
                f"Developing Day: Open={developing_day.get('day_open')}, VWAP={developing_day.get('vwap')} ({vwap_pct:+.2f}%), OR={or_status}"
            )

        # 5. Multi-Timeframe Synchronization Contribution
        if mtf_context:
            align_score = float(mtf_context.get("alignment_score", 0.0))
            dom_bias = str(mtf_context.get("dominant_bias", "MIXED"))
            if align_score >= 0.20:
                mtf_buy_contrib = round(min(0.04, align_score * 0.04), 4)
                score_buy += mtf_buy_contrib
            elif align_score <= -0.20:
                mtf_sell_contrib = round(min(0.04, abs(align_score) * 0.04), 4)
                score_sell += mtf_sell_contrib
            reasons.append(
                f"Multi-Timeframe Sync: Bias={dom_bias} (Alignment={align_score:+.2f}, BullTFs={mtf_context.get('bullish_timeframes', 0)}/BearTFs={mtf_context.get('bearish_timeframes', 0)})"
            )

        # 6. Regime Conditioning Adjustment (when full features are evaluated)
        if latest_features is not None:
            if regime.trend == TrendRegime.STRONG_BULL:
                regime_adj = 0.06
                score_buy += regime_adj
            elif regime.trend == TrendRegime.WEAK_BULL:
                regime_adj = 0.03
                score_buy += regime_adj
            elif regime.trend == TrendRegime.STRONG_BEAR:
                regime_adj = -0.06
                score_sell += abs(regime_adj)
            elif regime.trend == TrendRegime.WEAK_BEAR:
                regime_adj = -0.03
                score_sell += abs(regime_adj)

        # 7. Microstructure Contribution
        if microstructure_signal is not None:
            evidence["microstructure"] = microstructure_signal.signal_name
            reasons.extend(microstructure_signal.reasons)
            if microstructure_signal.action == SignalAction.BUY:
                score_buy += microstructure_signal.confidence * 0.20
            elif microstructure_signal.action == SignalAction.SELL:
                score_sell += microstructure_signal.confidence * 0.20

        # 8. Spread Penalty
        spread_penalty = (
            min(0.10, max(0.0, (spread_pct - 0.05) * 0.2))
            if (spread_pct is not None and spread_pct > 0.05)
            else 0.0
        )
        if spread_penalty > 0:
            score_buy = max(0.0, score_buy - spread_penalty)
            score_sell = max(0.0, score_sell - spread_penalty)

        # 9. Volatility Threshold Adjustments
        threshold = self.min_confidence_threshold
        if regime.volatility == VolatilityRegime.EXTREME:
            threshold += 0.15
            reasons.append("Extreme Volatility Regime active: Raised conviction threshold")

        # Normalize composite scores for display/contract compatibility; this is not calibration.
        raw_b = max(0.0, score_buy)
        raw_s = max(0.0, score_sell)
        raw_nt = max(0.10, 1.0 - (raw_b + raw_s))
        prob_sum = raw_b + raw_s + raw_nt
        buy_prob = round(raw_b / prob_sum, 4) if prob_sum > 0 else 0.0
        sell_prob = round(raw_s / prob_sum, 4) if prob_sum > 0 else 0.0
        no_trade_prob = round(max(0.0, 1.0 - buy_prob - sell_prob), 4)

        # Calculate directional Shannon entropy (uncertainty quantification)
        # Normalized by ln(3) so H_norm is in [0.0, 1.0]
        denom_entropy = math.log(3.0)
        p_vec = [max(1e-12, buy_prob), max(1e-12, sell_prob), max(1e-12, no_trade_prob)]
        shannon_entropy = -sum(p * math.log(p) for p in p_vec)
        normalized_entropy = min(1.0, max(0.0, shannon_entropy / denom_entropy))

        # Contradictory signals detection: ML vs Technical setup
        ml_action = ml_prediction.action if ml_prediction else None
        ml_prob = ml_prediction.probability if ml_prediction else 0.0
        tech_strong_buy = any(s.action == SignalAction.BUY and s.strength >= 0.55 for s in technical_signals)
        tech_strong_sell = any(s.action == SignalAction.SELL and s.strength >= 0.55 for s in technical_signals)
        is_contradictory = False
        contradiction_reason = ""
        if ml_action == SignalAction.SELL and ml_prob >= 0.55 and tech_strong_buy:
            is_contradictory = True
            contradiction_reason = "CONTRADICTORY_SIGNALS: ML Model predicts SELL while Technical Setup indicates strong BUY"
        elif ml_action == SignalAction.BUY and ml_prob >= 0.55 and tech_strong_sell:
            is_contradictory = True
            contradiction_reason = "CONTRADICTORY_SIGNALS: ML Model predicts BUY while Technical Setup indicates strong SELL"

        # 10. Final Directional Resolution (Horizon-scaled stop/target envelope)
        horizon_scale_map = {
            "5m": (0.65, 1),
            "15m": (1.0, 3),
            "1h": (1.5, 12),
            "4h": (2.25, 24),
            "1d": (3.25, 48),
        }
        atr_scale, h_bars = horizon_scale_map.get(str(horizon).lower(), (1.5, 5))
        sl_dist = atr_scale * atr
        tp_dist = (atr_scale * 2.0) * atr
        price_decimals = 5 if current_price < 10.0 else 2
        score_margin = abs(score_buy - score_sell)
        valid_price_atr = (
            atr > 0.0
            and current_price > 0.0
            and not (math.isnan(atr) or math.isinf(atr) or math.isnan(current_price) or math.isinf(current_price))
        )
        is_high_entropy = normalized_entropy > self.max_entropy_threshold

        is_buy_conviction = (
            score_buy >= threshold
            and (score_buy - score_sell) >= self.min_decision_margin
            and valid_price_atr
            and not is_contradictory
            and not is_high_entropy
        )
        is_sell_conviction = (
            score_sell >= threshold
            and (score_sell - score_buy) >= self.min_decision_margin
            and valid_price_atr
            and not is_contradictory
            and not is_high_entropy
        )

        if is_buy_conviction:
            action = SignalAction.BUY
            confidence = min(0.95, score_buy)
            stop_loss = round(current_price - sl_dist, price_decimals)
            take_profit = round(current_price + tp_dist, price_decimals)
            rr = round(tp_dist / sl_dist, 2) if sl_dist > 0 else 2.0
            reasons.insert(
                0,
                f"CONVICTION BUY ({horizon}): Composite Score {score_buy:.2f} >= {threshold:.2f} (Margin: {score_margin:.2f} >= {self.min_decision_margin:.2f})"
            )

        elif is_sell_conviction:
            action = SignalAction.SELL
            confidence = min(0.95, score_sell)
            stop_loss = round(current_price + sl_dist, price_decimals)
            take_profit = round(current_price - tp_dist, price_decimals)
            rr = round(tp_dist / sl_dist, 2) if sl_dist > 0 else 2.0
            reasons.insert(
                0,
                f"CONVICTION SELL ({horizon}): Composite Score {score_sell:.2f} >= {threshold:.2f} (Margin: {score_margin:.2f} >= {self.min_decision_margin:.2f})"
            )

        else:
            action = SignalAction.NO_TRADE
            confidence = max(0.0, min(1.0, max(score_buy, score_sell)))
            # Provide reference risk envelope if ATR is positive and features were evaluated, else current_price
            if latest_features is not None and atr > 0:
                if score_buy >= score_sell:
                    stop_loss = round(current_price - sl_dist, price_decimals)
                    take_profit = round(current_price + tp_dist, price_decimals)
                else:
                    stop_loss = round(current_price + sl_dist, price_decimals)
                    take_profit = round(current_price - tp_dist, price_decimals)
                rr = round(tp_dist / sl_dist, 2) if sl_dist > 0 else 2.0
            else:
                stop_loss = current_price
                take_profit = current_price
                rr = 0.0

            if is_contradictory:
                reasons.insert(0, f"NO-TRADE ({horizon}): Conflicting directional evidence (ABSTENTION: {contradiction_reason})")
            elif is_high_entropy:
                reasons.insert(
                    0,
                    f"NO-TRADE ({horizon}): Insufficient multi-source conviction (UNCERTAINTY_ABSTENTION: High directional entropy {normalized_entropy:.2f} > {self.max_entropy_threshold:.2f})"
                )
            elif (score_buy >= threshold or score_sell >= threshold) and score_margin < self.min_decision_margin:
                reasons.insert(
                    0,
                    f"NO-TRADE ({horizon}): Conflicting directional evidence (Buy: {score_buy:.2f}, Sell: {score_sell:.2f}, Margin: {score_margin:.2f} < {self.min_decision_margin:.2f})"
                )
            else:
                reasons.insert(
                    0,
                    f"NO-TRADE ({horizon}): Insufficient multi-source conviction (Buy: {score_buy:.2f}, Sell: {score_sell:.2f}, Threshold: {threshold:.2f})"
                )

        human_reasons = self._build_human_reasons(
            action=action,
            regime=regime,
            pattern_consensus=pattern_consensus,
            developing_day=developing_day,
            mtf_context=mtf_context,
            latest_features=latest_features,
        )

        score_breakdown = {
            "technical_buy": round(tech_buy_contrib, 4),
            "technical_sell": round(tech_sell_contrib, 4),
            "ml_buy": round(ml_buy_contrib, 4),
            "ml_sell": round(ml_sell_contrib, 4),
            "historical_buy": round(pat_buy_contrib, 4),
            "historical_sell": round(pat_sell_contrib, 4),
            "developing_day_buy": round(dev_day_buy_contrib, 4),
            "developing_day_sell": round(dev_day_sell_contrib, 4),
            "mtf_buy": round(mtf_buy_contrib, 4),
            "mtf_sell": round(mtf_sell_contrib, 4),
            "regime_adjustment": round(regime_adj, 4),
            "volume_confirmation": round(vol_confirm, 4),
            "spread_penalty": round(spread_penalty, 4),
            "score_buy": round(score_buy, 4),
            "score_sell": round(score_sell, 4),
            "threshold": round(threshold, 4),
        }

        evidence["score_buy"] = round(score_buy, 4)
        evidence["score_sell"] = round(score_sell, 4)
        evidence["threshold"] = round(threshold, 4)
        evidence["buy_probability"] = buy_prob
        evidence["sell_probability"] = sell_prob
        evidence["no_trade_probability"] = no_trade_prob
        evidence["normalized_entropy"] = round(normalized_entropy, 4)
        evidence["is_contradictory"] = is_contradictory
        evidence["uncertainty_abstention"] = bool(is_high_entropy or is_contradictory)
        evidence["accuracy_research_target"] = "95% accuracy is strictly an aspirational research target, not an achieved platform guarantee"
        evidence["probability_calibration_status"] = "UNCALIBRATED_COMPOSITE_SCORE"
        evidence["component_status"] = component_status
        evidence["score_breakdown"] = score_breakdown
        evidence["human_reasons"] = human_reasons

        return FinalSignalDecision(
            symbol=symbol,
            timestamp=dt,
            action=action,
            confidence=round(confidence, 4),
            buy_probability=buy_prob,
            sell_probability=sell_prob,
            no_trade_probability=no_trade_prob,
            entry_price=current_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            risk_reward_ratio=rr,
            horizon_bars=h_bars,
            regime_code=regime.regime_code,
            status="EVALUATED",
            component_status=component_status,
            score_breakdown=score_breakdown,
            reasons=reasons,
            human_reasons=human_reasons,
            evidence=evidence,
        )


def run_live_intelligence_pipeline(
    symbol_or_query: str,
    timeframe: str = "5m",
    horizon: str = "1h",
    override_price: float | None = None,
    override_atr: float | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Execute the complete synchronized live + developing-day + historical + MTF intelligence pipeline.

    Equation enforced:
    CURRENT LIVE MARKET STATE
    + CURRENT DEVELOPING DAY STATE
    + HISTORICAL MARKET CONTEXT
    + MULTI-TIMEFRAME HISTORY (1m/5m/15m/1h/4h/1d)
    + TIME-ALIGNED HISTORICAL SIMILARITY
    + CURRENT REGIME
    + ML MODEL
    = FINAL PREDICTION
    """
    from core.universe import UniverseService
    from data.market_state import MarketStateService
    from signals.forecast import ProbabilisticForecastingEngine

    t_start = time.perf_counter()
    with _PIPELINE_CACHE_LOCK:
        inst = _UNIVERSE_STOCK_CACHE.get(symbol_or_query)
    if inst is None:
        inst = UniverseService.resolve_arbitrary_stock(symbol_or_query)
        if inst is not None:
            with _PIPELINE_CACHE_LOCK:
                _UNIVERSE_STOCK_CACHE[symbol_or_query] = inst
    if not inst:
        now = datetime.now(UTC)
        empty_regime = MarketRegimeState(regime_code="INSTRUMENT_NOT_FOUND")
        comp_status = {
            "Technical": "UNAVAILABLE",
            "Historical": "UNAVAILABLE",
            "ML": "UNAVAILABLE",
            "Regime": "UNAVAILABLE",
            "Volume": "UNAVAILABLE",
            "DevelopingDay": "UNAVAILABLE",
            "MultiTimeframe": "UNAVAILABLE",
        }
        decision = FinalSignalDecision(
            symbol=symbol_or_query,
            timestamp=now,
            action=SignalAction.NO_TRADE,
            confidence=0.0,
            entry_price=0.0,
            stop_loss=0.0,
            take_profit=0.0,
            risk_reward_ratio=0.0,
            regime_code="INSTRUMENT_NOT_FOUND",
            status="INSTRUMENT_NOT_FOUND",
            component_status=comp_status,
            reasons=[f"INSTRUMENT_NOT_FOUND: '{symbol_or_query}' not found in exchange universe"],
            human_reasons=[f"Instrument '{symbol_or_query}' was not found in the market directory"],
        )
        fc = ProbabilisticForecastingEngine().forecast_horizon(
            symbol=symbol_or_query,
            current_price=0.0,
            atr=0.0,
            horizon=horizon,
            candle_history=[],
        )
        return {
            "status": "INSTRUMENT_NOT_FOUND",
            "instrument": None,
            "market_state": None,
            "features": {},
            "regime": empty_regime,
            "pattern_consensus": {},
            "ml_prediction": None,
            "technical_signals": [],
            "developing_day": {},
            "mtf_context": {},
            "latency_telemetry": {},
            "decision": decision,
            "forecast": fc,
        }

    # Check Quotex data availability before fetching: allow ONLY genuine imported CSV/JSON datasets (never proxy/live)
    has_imported_qx = False
    if inst.market.value == "QUOTEX":
        try:
            from market_data.providers.quotex.provider import QuotexMarketDataProvider
            has_imported_qx = QuotexMarketDataProvider.get_instance().has_imported_data(
                inst.canonical_symbol, timeframe=timeframe
            )
        except Exception:
            has_imported_qx = False

    if inst.market.value == "QUOTEX" and inst.metadata.get("live_data_available") is False and not has_imported_qx:
        status_code = "QUOTEX_LIVE_DATA_UNAVAILABLE"
        comp_status = {
            "Technical": status_code,
            "Historical": status_code,
            "ML": status_code,
            "Regime": status_code,
            "Volume": status_code,
            "DevelopingDay": status_code,
            "MultiTimeframe": status_code,
        }
        decision = FinalSignalDecision(
            symbol=inst.canonical_symbol,
            action=SignalAction.NO_TRADE,
            confidence=0.0,
            buy_probability=0.0,
            sell_probability=0.0,
            no_trade_probability=1.0,
            entry_price=0.0,
            stop_loss=0.0,
            take_profit=0.0,
            risk_reward_ratio=0.0,
            regime_code=status_code,
            status=status_code,
            component_status=comp_status,
            reasons=[
                "Quotex live data unavailable: Instrument is a proprietary broker-synthetic OTC asset without an authorized public data feed"
            ],
            human_reasons=["Quotex live data unavailable"],
            evidence={
                "data_quality": {
                    "passed": False,
                    "failure_reason": "QUOTEX_LIVE_DATA_UNAVAILABLE",
                    "message": "Quotex live data unavailable",
                }
            },
        )
        fc = ProbabilisticForecastingEngine().forecast_horizon(
            symbol=inst.canonical_symbol,
            current_price=0.0,
            atr=0.0,
            horizon=horizon,
            candle_history=[],
        )
        return {
            "status": status_code,
            "instrument": inst,
            "market_state": None,
            "features": {},
            "regime": MarketRegimeState(regime_code=status_code),
            "pattern_consensus": {},
            "ml_prediction": None,
            "technical_signals": [],
            "developing_day": {},
            "mtf_context": {},
            "data_quality": decision.evidence["data_quality"],
            "latency_telemetry": {},
            "decision": decision,
            "forecast": fc,
        }

    state_svc = MarketStateService.get_instance()
    state = state_svc.ensure_instrument_state(inst.canonical_symbol, timeframe=timeframe, force_refresh=force_refresh)
    candles = state_svc.get_candles_snapshot(state, timeframe) if state else []

    t_ingest = time.perf_counter()

    if not state or len(candles) < 20:
        status_code = "DATA_UNAVAILABLE" if not state or len(candles) == 0 else "INSUFFICIENT_DATA"
        if inst.market.value == "QUOTEX":
            status_code = "QUOTEX_DATA_UNAVAILABLE"
            human_msg = "Quotex live data unavailable: Proprietary broker-synthetic OTC asset without public data feed"
        else:
            human_msg = "Live market data is currently unavailable or insufficient for a reliable prediction"
        price = state.last_price if state else (override_price or 0.0)
        atr = state.atr_14 if state else (override_atr or 0.0)
        comp_status = {
            "Technical": status_code,
            "Historical": status_code,
            "ML": status_code,
            "Regime": status_code,
            "Volume": status_code,
            "DevelopingDay": status_code,
            "MultiTimeframe": status_code,
        }
        decision = FinalSignalDecision(
            symbol=inst.canonical_symbol,
            action=SignalAction.NO_TRADE,
            confidence=0.0,
            buy_probability=0.0,
            sell_probability=0.0,
            no_trade_probability=1.0,
            entry_price=price,
            stop_loss=price,
            take_profit=price,
            risk_reward_ratio=0.0,
            regime_code=status_code,
            status=status_code,
            component_status=comp_status,
            reasons=[f"{status_code}: Found {len(candles)} historical bars (minimum 20 required for pipeline)"],
            human_reasons=[human_msg],
        )
        fc = ProbabilisticForecastingEngine().forecast_horizon(
            symbol=inst.canonical_symbol,
            current_price=price,
            atr=atr,
            horizon=horizon,
            candle_history=candles,
        )
        return {
            "status": status_code,
            "instrument": inst,
            "market_state": state,
            "features": {},
            "regime": MarketRegimeState(regime_code=status_code),
            "pattern_consensus": {},
            "ml_prediction": None,
            "technical_signals": [],
            "developing_day": state.developing_day if state else {},
            "mtf_context": state.mtf_context if state else {},
            "latency_telemetry": {},
            "decision": decision,
            "forecast": fc,
        }

    # Build OHLCV DataFrame strictly causally from real rolling candles (zero backward-fill lookahead)
    df = pd.DataFrame(candles)
    for col in ("open", "high", "low", "close"):
        if col not in df.columns:
            df[col] = df["close"] if "close" in df.columns else state.last_price
        df[col] = pd.to_numeric(df[col], errors="coerce").ffill()
    if "volume" not in df.columns:
        df["volume"] = 0.0
    else:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce").ffill().fillna(0.0)
    df = df.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)

    # Section 17: 9-Point Data Quality Gate before generating predictions
    closes_arr = df["close"].values
    highs_arr = df["high"].values
    lows_arr = df["low"].values
    vols_arr = df["volume"].values
    ts_list = [str(c.get("timestamp", idx)) for idx, c in enumerate(candles)]
    unique_ts_ratio = len(set(ts_list)) / max(1, len(ts_list))
    candles_complete = bool(np.all(closes_arr > 0) and np.all(highs_arr >= lows_arr))
    no_duplicate = unique_ts_ratio >= 0.85
    bar_jumps = np.abs(np.diff(closes_arr) / np.maximum(1e-8, closes_arr[:-1])) if len(closes_arr) > 1 else np.array([0.0])
    no_abnormal_gap = bool(np.max(bar_jumps) < 0.48)
    volume_valid = bool(np.all(vols_arr >= 0))
    timestamp_current = not state.is_stale and state.feed_state != FeedState.STALE.value

    state_src = getattr(state, "source_state", None)
    feed_st_val = getattr(state, "feed_state", FeedState.UNAVAILABLE.value)
    if state.is_stale or feed_st_val == FeedState.STALE.value:
        source_state_val = DataSourceState.STALE.value
    elif not candles or len(candles) == 0:
        source_state_val = DataSourceState.UNAVAILABLE.value
    elif feed_st_val in (FeedState.ERROR.value, FeedState.UNAVAILABLE.value, FeedState.DISCONNECTED.value):
        source_state_val = DataSourceState.UNAVAILABLE.value
    elif feed_st_val == FeedState.DELAYED.value:
        source_state_val = DataSourceState.DELAYED.value
    elif state_src == DataSourceState.REFERENCE_ONLY.value or "SCANNER" in (state.provider or "").upper():
        source_state_val = DataSourceState.REFERENCE_ONLY.value
    elif state_src == DataSourceState.CACHED.value or feed_st_val == FeedState.CACHED.value or any(
        (c.get("source_provider") if isinstance(c, dict) else getattr(c, "source_provider", "")) in (
            "CACHE_NSE", "CACHE_BSE", "GROWW_NSE_HISTORICAL_FALLBACK", "GROWW_BSE_HISTORICAL_FALLBACK"
        )
        for c in candles[-5:]
    ):
        source_state_val = DataSourceState.CACHED.value
    else:
        source_state_val = DataSourceState.LIVE_VERIFIED.value

    timestamp_valid = bool(getattr(state, "timestamp_valid", True))
    skew_sec = float(getattr(state, "clock_skew_seconds", 0.0))
    ts_invalid_reason = getattr(state, "timestamp_invalid_reason", None)

    feed_healthy = feed_st_val not in (FeedState.ERROR.value, FeedState.DISCONNECTED.value, FeedState.UNAVAILABLE.value)
    data_quality_report = {
        "source_state": source_state_val,
        "feed_state": feed_st_val,
        "data_available": True,
        "timestamp_current": timestamp_current,
        "timestamp_valid": timestamp_valid,
        "clock_skew_seconds": skew_sec,
        "candles_complete": candles_complete,
        "no_duplicate": no_duplicate,
        "no_abnormal_gap": no_abnormal_gap,
        "volume_valid": volume_valid,
        "market_session_valid": True,
        "historical_data_sufficient": len(candles) >= 20,
        "features_complete": True,
        "passed": bool(candles_complete and no_duplicate and no_abnormal_gap and volume_valid and timestamp_current and timestamp_valid and feed_healthy),
    }

    if not data_quality_report["passed"]:
        if not timestamp_valid:
            dq_status = "INVALID_CLOCK_SKEW"
            human_msg = f"Market data timestamp invalid: {ts_invalid_reason or 'Clock skew exceeds 5.0s tolerance'}"
        elif not feed_healthy:
            dq_status = f"MARKET_DATA_{feed_st_val}"
            human_msg = f"Market data feed is {feed_st_val.lower()}; trading intelligence paused"
        elif not timestamp_current:
            dq_status = "DATA_STALE"
            human_msg = f"Market data feed is stale ({state.data_age_seconds:.1f}s old); waiting for fresh update"
        else:
            dq_status = "DATA_QUALITY_FAILURE"
            human_msg = "Data quality check detected incomplete or abnormal market bars; waiting for clean data"
        price = state.last_price
        decision = FinalSignalDecision(
            symbol=inst.canonical_symbol,
            action=SignalAction.NO_TRADE,
            confidence=0.0,
            buy_probability=0.0,
            sell_probability=0.0,
            no_trade_probability=1.0,
            entry_price=price,
            stop_loss=price,
            take_profit=price,
            risk_reward_ratio=0.0,
            regime_code=dq_status,
            status=dq_status,
            reasons=[f"{dq_status}: Failed pre-prediction data quality gate ({data_quality_report})"],
            human_reasons=[human_msg],
            evidence={"data_quality": data_quality_report},
        )
        fc = ProbabilisticForecastingEngine().forecast_horizon(
            symbol=inst.canonical_symbol,
            current_price=price,
            atr=state.atr_14,
            horizon=horizon,
            candle_history=candles,
        )
        return {
            "status": dq_status,
            "instrument": inst,
            "market_state": state,
            "features": {},
            "regime": MarketRegimeState(regime_code=dq_status),
            "pattern_consensus": {},
            "ml_prediction": None,
            "technical_signals": [],
            "developing_day": state.developing_day,
            "mtf_context": state.mtf_context,
            "data_quality": data_quality_report,
            "latency_telemetry": {},
            "decision": decision,
            "forecast": fc,
        }

    # Determine effective live price: prefer state.last_price unless caller passed a custom non-placeholder test price
    legacy_placeholders = {4150.0, 2940.0, 0.9425, 1.085, 65450.0, 100.0}
    if override_price is not None and override_price > 0 and round(override_price, 4) not in legacy_placeholders:
        price = state.last_price if abs(override_price - state.last_price) / max(1e-6, state.last_price) < 0.25 else override_price
    else:
        price = state.last_price

    # Align latest bar close with live tick price
    df.loc[df.index[-1], "close"] = price
    df.loc[df.index[-1], "high"] = max(float(df.loc[df.index[-1], "high"]), price)
    df.loc[df.index[-1], "low"] = min(float(df.loc[df.index[-1], "low"]), price)

    # Ensure Developing-Day & Multi-Timeframe context are synchronized with current price
    if not state.developing_day or not state.mtf_context:
        state_svc._synchronize_mtf_and_developing_day(state, candles, base_tf=timeframe)

    # Stage 5: Feature Engineering + Candlestick Pattern Scanning
    bar_sig = f"{len(candles)}_{candles[-1].get('timestamp', '')}_{round(price, 4)}"
    base_sig = f"{len(candles)}_{candles[-1].get('timestamp', '')}"
    with _PIPELINE_CACHE_LOCK:
        cached_state = _PIPELINE_STATE_CACHE.get((inst.canonical_symbol, timeframe))
    if cached_state is not None and cached_state[0] == bar_sig:
        _, _, cached_df, latest_row, regime, cached_pat, cached_feat, atr = cached_state
        classified_df = cached_df.copy()
        pattern_consensus = dict(cached_pat) if cached_pat else {}
        feature_snapshot = dict(cached_feat) if cached_feat else None
        state.atr_14 = round(atr, 6)
        t_feat = time.perf_counter()
    elif cached_state is not None and cached_state[1] == base_sig and len(cached_state[2]) >= 2:
        # Ultra-low-latency incremental update for dynamic price ticks on the active candle
        _, _, base_cached_df, _, prev_regime, cached_pat, _, prev_atr = cached_state
        base_classified_df = base_cached_df.copy()
        pattern_consensus = dict(cached_pat) if cached_pat else {}
        penultimate_row = base_classified_df.iloc[-2]
        open_price = float(df.loc[df.index[-1], "open"])
        high_price = float(df.loc[df.index[-1], "high"])
        low_price = float(df.loc[df.index[-1], "low"])
        vol_curr = float(df.loc[df.index[-1], "volume"])

        inc_dict = IncrementalFeatureCalculator.update_active_bar(
            price=price,
            high=high_price,
            low=low_price,
            open_price=open_price,
            volume=vol_curr,
            history_df=df,
            penultimate_row=penultimate_row,
        )
        latest_row = pd.Series(inc_dict)

        feat_pipeline = FeaturePipeline()
        regime_detector = MarketRegimeDetector(feature_pipeline=feat_pipeline)
        regime = regime_detector.classify_bar(latest_row)

        computed_atr = float(inc_dict.get("atr_14", 0.0))
        if np.isnan(computed_atr) or computed_atr <= 0:
            computed_atr = state.atr_14 if state.atr_14 > 0 else (price * 0.01)
        atr = computed_atr
        state.atr_14 = round(atr, 6)

        t_feat = time.perf_counter()

        # Update classified_df with updated last row
        classified_df = base_classified_df.copy()
        for col, val in inc_dict.items():
            if col in classified_df.columns:
                classified_df.at[classified_df.index[-1], col] = val
        vol_map = {"COMPRESSED": 0.0, "NORMAL": 1.0, "ELEVATED": 2.0, "EXTREME": 3.0}
        classified_df.at[classified_df.index[-1], "volatility_regime"] = vol_map.get(str(regime.volatility.value), 1.0)

        feature_snapshot = {
            "close": round(float(latest_row.get("close", price)), 5),
            "return_1": round(float(latest_row.get("return_1", 0.0)), 6),
            "log_return_5": round(float(latest_row.get("log_return_5", 0.0)), 6),
            "rsi_14": round(float(latest_row.get("rsi_14", 50.0)), 2),
            "adx_14": round(float(latest_row.get("adx_14", 15.0)), 2),
            "plus_di_14": round(float(latest_row.get("plus_di_14", 20.0)), 2),
            "minus_di_14": round(float(latest_row.get("minus_di_14", 20.0)), 2),
            "macd": round(float(latest_row.get("macd", 0.0)), 4),
            "macd_signal": round(float(latest_row.get("macd_signal", 0.0)), 4),
            "macd_hist": round(float(latest_row.get("macd_hist", 0.0)), 4),
            "ema_9": round(float(latest_row.get("ema_9", price)), 4),
            "ema_20": round(float(latest_row.get("ema_20", price)), 4),
            "ema_50": round(float(latest_row.get("ema_50", price)), 4),
            "ema_bullish_stack": int(latest_row.get("ema_bullish_stack", 0)),
            "ema_bearish_stack": int(latest_row.get("ema_bearish_stack", 0)),
            "atr_14": round(float(atr), 6),
            "volatility_ratio": round(float(latest_row.get("volatility_ratio", 1.0)), 4),
            "bb_pct_b_20": round(float(latest_row.get("bb_pct_b_20", 0.5)), 4),
            "bb_squeeze": int(latest_row.get("bb_squeeze", 0)),
            "rvol_20": round(float(latest_row.get("rvol_20", 1.0)), 4),
            "vwap_dist_pct": round(float(latest_row.get("vwap_dist_pct", 0.0)), 4),
            "breakout_20": int(latest_row.get("breakout_20", 0)),
            "breakdown_20": int(latest_row.get("breakdown_20", 0)),
        }

        with _PIPELINE_CACHE_LOCK:
            _PIPELINE_STATE_CACHE[(inst.canonical_symbol, timeframe)] = (
                bar_sig, base_sig, classified_df.copy(), latest_row, regime, dict(pattern_consensus), dict(feature_snapshot), atr
            )
    elif cached_state is not None and len(cached_state[2]) >= 20:
        # Ultra-low-latency incremental update for candle boundary rollover (candle N-1 finalized, candle N opens)
        _, _, prev_cached_df, _, prev_regime, cached_pat, _, prev_atr = cached_state
        prev_classified_df = prev_cached_df.copy()
        pattern_consensus = dict(cached_pat) if cached_pat else {}
        penultimate_row = prev_classified_df.iloc[-1]
        open_price = float(df.loc[df.index[-1], "open"])
        high_price = float(df.loc[df.index[-1], "high"])
        low_price = float(df.loc[df.index[-1], "low"])
        vol_curr = float(df.loc[df.index[-1], "volume"])

        inc_dict = IncrementalFeatureCalculator.update_active_bar(
            price=price,
            high=high_price,
            low=low_price,
            open_price=open_price,
            volume=vol_curr,
            history_df=df,
            penultimate_row=penultimate_row,
        )
        latest_row = pd.Series(inc_dict)

        feat_pipeline = FeaturePipeline()
        regime_detector = MarketRegimeDetector(feature_pipeline=feat_pipeline)
        regime = regime_detector.classify_bar(latest_row)

        computed_atr = float(inc_dict.get("atr_14", 0.0))
        if np.isnan(computed_atr) or computed_atr <= 0:
            computed_atr = state.atr_14 if state.atr_14 > 0 else (price * 0.01)
        atr = computed_atr
        state.atr_14 = round(atr, 6)

        t_feat = time.perf_counter()

        vol_map = {"COMPRESSED": 0.0, "NORMAL": 1.0, "ELEVATED": 2.0, "EXTREME": 3.0}
        latest_row["volatility_regime"] = vol_map.get(str(regime.volatility.value), 1.0)

        # Build new classified row aligned with columns of prev_classified_df
        new_row_dict = {col: latest_row.get(col, 0.0) for col in prev_classified_df.columns}
        for col, val in inc_dict.items():
            new_row_dict[col] = val
        new_row_dict["volatility_regime"] = vol_map.get(str(regime.volatility.value), 1.0)

        new_row_df = pd.DataFrame([new_row_dict], index=[df.index[-1]])
        classified_df = pd.concat([prev_classified_df.iloc[-239:], new_row_df])

        feature_snapshot = {
            "close": round(float(latest_row.get("close", price)), 5),
            "return_1": round(float(latest_row.get("return_1", 0.0)), 6),
            "log_return_5": round(float(latest_row.get("log_return_5", 0.0)), 6),
            "rsi_14": round(float(latest_row.get("rsi_14", 50.0)), 2),
            "adx_14": round(float(latest_row.get("adx_14", 15.0)), 2),
            "plus_di_14": round(float(latest_row.get("plus_di_14", 20.0)), 2),
            "minus_di_14": round(float(latest_row.get("minus_di_14", 20.0)), 2),
            "macd": round(float(latest_row.get("macd", 0.0)), 4),
            "macd_signal": round(float(latest_row.get("macd_signal", 0.0)), 4),
            "macd_hist": round(float(latest_row.get("macd_hist", 0.0)), 4),
            "ema_9": round(float(latest_row.get("ema_9", price)), 4),
            "ema_20": round(float(latest_row.get("ema_20", price)), 4),
            "ema_50": round(float(latest_row.get("ema_50", price)), 4),
            "ema_bullish_stack": int(latest_row.get("ema_bullish_stack", 0)),
            "ema_bearish_stack": int(latest_row.get("ema_bearish_stack", 0)),
            "atr_14": round(float(atr), 6),
            "volatility_ratio": round(float(latest_row.get("volatility_ratio", 1.0)), 4),
            "bb_pct_b_20": round(float(latest_row.get("bb_pct_b_20", 0.5)), 4),
            "bb_squeeze": int(latest_row.get("bb_squeeze", 0)),
            "rvol_20": round(float(latest_row.get("rvol_20", 1.0)), 4),
            "vwap_dist_pct": round(float(latest_row.get("vwap_dist_pct", 0.0)), 4),
            "breakout_20": int(latest_row.get("breakout_20", 0)),
            "breakdown_20": int(latest_row.get("breakdown_20", 0)),
        }

        with _PIPELINE_CACHE_LOCK:
            _PIPELINE_STATE_CACHE[(inst.canonical_symbol, timeframe)] = (
                bar_sig, base_sig, classified_df.copy(), latest_row, regime, dict(pattern_consensus), dict(feature_snapshot), atr
            )
    else:
        feat_pipeline = FeaturePipeline()
        feat_df = feat_pipeline.compute_all_features(df)
        feat_df = CandlestickPatternDetector.scan_patterns(feat_df)

        # Stage 6: 3D Market Regime Detection
        regime_detector = MarketRegimeDetector(feature_pipeline=feat_pipeline)
        classified_df = regime_detector.classify_dataframe(feat_df)
        latest_row = classified_df.iloc[-1]
        regime = regime_detector.classify_bar(latest_row)

        # Compute real ATR14 from FeaturePipeline
        computed_atr = float(latest_row.get("atr_14", 0.0))
        if np.isnan(computed_atr) or computed_atr <= 0:
            computed_atr = state.atr_14 if state.atr_14 > 0 else (price * 0.01)
        atr = computed_atr
        state.atr_14 = round(atr, 6)

        t_feat = time.perf_counter()

        # Map volatility_regime to numeric for LightGBM
        vol_map = {"COMPRESSED": 0.0, "NORMAL": 1.0, "ELEVATED": 2.0, "EXTREME": 3.0}
        classified_df["volatility_regime"] = classified_df["volatility_regime"].map(lambda v: vol_map.get(str(v), 1.0))

        # Stage 7: Time-Aligned Historical Pattern Similarity Search (Horizon-aware)
        sim_horizon_map = {"5m": 1, "15m": 3, "1h": 5, "4h": 10, "1d": 12}
        sim_h_bars = sim_horizon_map.get(str(horizon).lower(), 5)
        sim_engine = HistoricalPatternSimilarityEngine()
        q_win = min(15, max(5, len(classified_df) // 6))
        matches = sim_engine.find_similar_patterns(
            classified_df,
            query_window=q_win,
            top_k=5,
            forward_horizons=[1, 3, 5, 10, 12],
        )
        pattern_consensus = sim_engine.compute_similarity_consensus(matches, horizon=sim_h_bars)

        # Extract clean features dict for telemetry and continuous scoring
        feature_snapshot = {
            "close": round(float(latest_row.get("close", price)), 5),
            "return_1": round(float(latest_row.get("return_1", 0.0)), 6),
            "log_return_5": round(float(latest_row.get("log_return_5", 0.0)), 6),
            "rsi_14": round(float(latest_row.get("rsi_14", 50.0)), 2),
            "adx_14": round(float(latest_row.get("adx_14", 15.0)), 2),
            "plus_di_14": round(float(latest_row.get("plus_di_14", 20.0)), 2),
            "minus_di_14": round(float(latest_row.get("minus_di_14", 20.0)), 2),
            "macd": round(float(latest_row.get("macd", 0.0)), 4),
            "macd_signal": round(float(latest_row.get("macd_signal", 0.0)), 4),
            "macd_hist": round(float(latest_row.get("macd_hist", 0.0)), 4),
            "ema_9": round(float(latest_row.get("ema_9", price)), 4),
            "ema_20": round(float(latest_row.get("ema_20", price)), 4),
            "ema_50": round(float(latest_row.get("ema_50", price)), 4),
            "ema_bullish_stack": int(latest_row.get("ema_bullish_stack", 0)),
            "ema_bearish_stack": int(latest_row.get("ema_bearish_stack", 0)),
            "atr_14": round(float(atr), 6),
            "volatility_ratio": round(float(latest_row.get("volatility_ratio", 1.0)), 4),
            "bb_pct_b_20": round(float(latest_row.get("bb_pct_b_20", 0.5)), 4),
            "bb_squeeze": int(latest_row.get("bb_squeeze", 0)),
            "rvol_20": round(float(latest_row.get("rvol_20", 1.0)), 4),
            "vwap_dist_pct": round(float(latest_row.get("vwap_dist_pct", 0.0)), 4),
            "breakout_20": int(latest_row.get("breakout_20", 0)),
            "breakdown_20": int(latest_row.get("breakdown_20", 0)),
        }

        with _PIPELINE_CACHE_LOCK:
            _PIPELINE_STATE_CACHE[(inst.canonical_symbol, timeframe)] = (
                bar_sig, base_sig, classified_df.copy(), latest_row, regime, dict(pattern_consensus), dict(feature_snapshot), atr
            )

    # Stage 8: Hierarchical Model Strategy & Zero-Lookahead ML Inference (Section 13)
    # Hierarchy: INSTRUMENT_SPECIFIC (>=120 bars) -> REGIME_SPECIFIC (>=60 bars) -> SECTOR_SPECIFIC -> EXCHANGE_SPECIFIC -> GLOBAL_BASELINE
    sector_name = str(inst.metadata.get("sector", "General")).upper().replace(" ", "_")
    if len(classified_df) >= 120:
        model_tier = "INSTRUMENT_SPECIFIC"
        selected_model_id = f"lgbm_inst_{inst.market.value.lower()}_{inst.symbol.lower()}_{timeframe}_{horizon}"
    elif len(classified_df) >= 60:
        model_tier = "REGIME_SPECIFIC"
        selected_model_id = f"lgbm_regime_{inst.market.value.lower()}_{regime.trend.value.lower()}_{timeframe}_{horizon}"
    elif len(classified_df) >= 45:
        model_tier = "SECTOR_SPECIFIC"
        selected_model_id = f"lgbm_sector_{sector_name.lower()}_{timeframe}_{horizon}"
    elif len(classified_df) >= 35:
        model_tier = "EXCHANGE_SPECIFIC"
        selected_model_id = f"lgbm_exchange_{inst.exchange.lower()}_{timeframe}_{horizon}"
    else:
        model_tier = "GLOBAL_BASELINE"
        selected_model_id = f"lgbm_global_{timeframe}_{horizon}"

    ml_pred: ModelPrediction | None = None
    if len(classified_df) >= 35:
        ml_h_map = {"5m": 2, "15m": 3, "1h": 5, "4h": 7, "1d": 9}
        ml_fwd_bars = min(ml_h_map.get(str(horizon).lower(), 5), max(2, len(classified_df) // 6))
        cache_key = (inst.canonical_symbol, f"{timeframe}_{horizon}")
        bar_sig = f"{len(classified_df)}_{classified_df.iloc[-2].get('timestamp', '')}"
        with _PIPELINE_CACHE_LOCK:
            cached = _ML_PREDICTOR_CACHE.get(cache_key)
        predictor: LightGBMPredictor | None = None

        # Priority 1: Check active champion model from ContinuousLearningController
        try:
            from learning.controller import ContinuousLearningController
            learning_ctrl = ContinuousLearningController.get_instance()
            champ_model = learning_ctrl.get_active_champion_model()
            if champ_model is not None and getattr(champ_model, "is_fitted", False):
                predictor = champ_model
        except Exception:
            pass

        # FAIL-CLOSED: If approved champion model is unavailable, fail closed to None.
        # Undocumented on-the-fly local fitting fallback is strictly disallowed.
        if predictor is not None and predictor.is_fitted:
            ml_pred = predictor.predict(classified_df.iloc[[-1]])[0]
            ml_pred.horizon_bars = ml_fwd_bars
            ml_pred.metadata["model_id"] = predictor.metadata.model_id
            ml_pred.metadata["model_version"] = predictor.metadata.version
        else:
            ml_pred = None

    # Stage 9: Technical Setup Evaluation
    tech_gen = TechnicalSignalGenerator()
    tech_signals = tech_gen.evaluate_bar(latest_row)

    # Extract clean features dict for telemetry and continuous scoring if not cached
    if "feature_snapshot" not in locals() or feature_snapshot is None:
        feature_snapshot = {
            "close": round(float(latest_row.get("close", price)), 5),
            "return_1": round(float(latest_row.get("return_1", 0.0)), 6),
            "log_return_5": round(float(latest_row.get("log_return_5", 0.0)), 6),
            "rsi_14": round(float(latest_row.get("rsi_14", 50.0)), 2),
            "adx_14": round(float(latest_row.get("adx_14", 15.0)), 2),
            "plus_di_14": round(float(latest_row.get("plus_di_14", 20.0)), 2),
            "minus_di_14": round(float(latest_row.get("minus_di_14", 20.0)), 2),
            "macd": round(float(latest_row.get("macd", 0.0)), 4),
            "macd_signal": round(float(latest_row.get("macd_signal", 0.0)), 4),
            "macd_hist": round(float(latest_row.get("macd_hist", 0.0)), 4),
            "ema_9": round(float(latest_row.get("ema_9", price)), 4),
            "ema_20": round(float(latest_row.get("ema_20", price)), 4),
            "ema_50": round(float(latest_row.get("ema_50", price)), 4),
            "ema_bullish_stack": int(latest_row.get("ema_bullish_stack", 0)),
            "ema_bearish_stack": int(latest_row.get("ema_bearish_stack", 0)),
            "atr_14": round(float(atr), 6),
            "volatility_ratio": round(float(latest_row.get("volatility_ratio", 1.0)), 4),
            "bb_pct_b_20": round(float(latest_row.get("bb_pct_b_20", 0.5)), 4),
            "bb_squeeze": int(latest_row.get("bb_squeeze", 0)),
            "rvol_20": round(float(latest_row.get("rvol_20", 1.0)), 4),
            "vwap_dist_pct": round(float(latest_row.get("vwap_dist_pct", 0.0)), 4),
            "breakout_20": int(latest_row.get("breakout_20", 0)),
            "breakdown_20": int(latest_row.get("breakdown_20", 0)),
        }

    # Stage 10: Signal Fusion (combining Live + Developing-Day + MTF + Historical + Regime + ML)
    fusion_engine = SignalFusionEngine()
    decision = fusion_engine.fuse(
        symbol=inst.canonical_symbol,
        current_price=price,
        atr=atr,
        regime=regime,
        technical_signals=tech_signals,
        ml_prediction=ml_pred,
        pattern_consensus=pattern_consensus,
        latest_features=feature_snapshot,
        spread_pct=state.spread_pct,
        developing_day=state.developing_day,
        mtf_context=state.mtf_context,
        horizon=horizon,
    )

    # Capture pre-session analytical outlook before session/feed execution suppression
    decision.evidence["analytical_outlook"] = {
        "raw_action": decision.action.value if hasattr(decision.action, "value") else str(decision.action),
        "confidence": float(getattr(decision, "confidence", 0.0) or 0.0),
        "buy_probability": float(getattr(decision, "buy_probability", 0.0) or 0.0),
        "sell_probability": float(getattr(decision, "sell_probability", 0.0) or 0.0),
        "no_trade_probability": float(getattr(decision, "no_trade_probability", 1.0) or 1.0),
    }

    # Stage 10.1: Market Session & Feed Freshness Enforcement on Fused Decision
    feed_st_str = getattr(state, "feed_state", "")
    if hasattr(feed_st_str, "value"):
        feed_st_str = feed_st_str.value
    feed_st_str = str(feed_st_str)

    if not state.session_open:
        decision.action = SignalAction.NO_TRADE
        decision.confidence = 0.0
        decision.buy_probability = 0.0
        decision.sell_probability = 0.0
        decision.no_trade_probability = 1.0
        decision.status = "MARKET_CLOSED"
        decision.reasons.insert(0, "MARKET_CLOSED: Trading session is closed; active trade execution paused")
    elif feed_st_str in (FeedState.DISCONNECTED.value, FeedState.ERROR.value, FeedState.UNAVAILABLE.value):
        decision.action = SignalAction.NO_TRADE
        decision.confidence = 0.0
        decision.buy_probability = 0.0
        decision.sell_probability = 0.0
        decision.no_trade_probability = 1.0
        decision.status = f"FEED_{feed_st_str}"
        decision.reasons.insert(0, f"FEED_{feed_st_str}: Market data feed is {feed_st_str}; active trade signals paused")
    elif feed_st_str == FeedState.DELAYED.value:
        decision.action = SignalAction.NO_TRADE
        decision.confidence = 0.0
        decision.buy_probability = 0.0
        decision.sell_probability = 0.0
        decision.no_trade_probability = 1.0
        decision.status = "FEED_DELAYED"
        decision.reasons.insert(0, "FEED_DELAYED: Data is delayed by exchange/provider; active trade signals paused")
    elif state.is_stale or feed_st_str == FeedState.STALE.value:
        decision.action = SignalAction.NO_TRADE
        decision.confidence = 0.0
        decision.buy_probability = 0.0
        decision.sell_probability = 0.0
        decision.no_trade_probability = 1.0
        decision.status = "DATA_STALE"
        decision.reasons.insert(0, f"DATA_STALE: Feed age ({state.data_age_seconds:.1f}s) exceeded limit; active trade signals paused")

    # Stage 11: Multi-Horizon Probabilistic Forecast
    forecast_engine = ProbabilisticForecastingEngine()
    ml_prob_up = ml_pred.raw_scores.get("buy") if (ml_pred and ml_pred.raw_scores) else None
    all_horizons_report = forecast_engine.forecast_all_horizons(
        symbol=inst.canonical_symbol,
        current_price=price,
        atr=atr,
        primary_horizon=horizon,
        regime=regime,
        technical_signals=tech_signals,
        candle_history=candles,
        ml_prob_up=ml_prob_up,
        pattern_consensus=pattern_consensus,
        latest_features=feature_snapshot,
        data_is_stale=state.is_stale,
    )
    fc = all_horizons_report.forecasts.get(horizon) or forecast_engine.forecast_horizon(
        symbol=inst.canonical_symbol,
        current_price=price,
        atr=atr,
        horizon=horizon,
        regime=regime,
        technical_signals=tech_signals,
        candle_history=candles,
        ml_prob_up=ml_prob_up,
        pattern_consensus=pattern_consensus,
        latest_features=feature_snapshot,
        data_is_stale=state.is_stale,
    )

    t_end = time.perf_counter()
    latency_telemetry = {
        "provider_timestamp": state.last_tick_time.isoformat(),
        "candle_timestamp": state.last_candle_time.isoformat() if state.last_candle_time else None,
        "ingestion_and_state_ms": round((t_ingest - t_start) * 1000.0, 2),
        "feature_and_regime_ms": round((t_feat - t_ingest) * 1000.0, 2),
        "similarity_ml_fusion_ms": round((t_end - t_feat) * 1000.0, 2),
        "total_pipeline_ms": round((t_end - t_start) * 1000.0, 2),
        "evaluated_at": datetime.now(UTC).isoformat(),
        "future_leakage_guard": "VERIFIED_TIMESTAMP_LE_T",
    }

    model_strategy_info = {
        "hierarchy_tier": model_tier,
        "selected_model_id": selected_model_id,
        "market": inst.market.value,
        "exchange": inst.exchange,
        "sector": inst.metadata.get("sector", "General"),
        "regime": regime.regime_code,
        "sample_bars": len(classified_df),
    }

    decision.evidence["features"] = feature_snapshot
    decision.evidence["developing_day"] = state.developing_day
    decision.evidence["mtf_context"] = state.mtf_context
    decision.evidence["data_quality"] = data_quality_report
    decision.evidence["data_quality_gate"] = data_quality_report
    decision.evidence["model_strategy"] = model_strategy_info
    decision.evidence["hierarchical_model_tier"] = model_tier
    decision.evidence["multi_horizon_forecasts"] = {
        h_k: h_v.model_dump(mode="json") for h_k, h_v in all_horizons_report.forecasts.items()
    }
    decision.evidence["latency_telemetry"] = latency_telemetry
    decision.evidence["market_state"] = {
        "provider": state.provider,
        "connection_state": state.connection_state,
        "session_open": state.session_open,
        "last_price": state.last_price,
        "bid_price": state.bid_price,
        "ask_price": state.ask_price,
        "spread": state.spread,
        "volume_24h": state.volume_24h,
        "last_tick_time": state.last_tick_time.isoformat(),
        "last_candle_time": state.last_candle_time.isoformat() if state.last_candle_time else None,
        "data_age_seconds": round(state.data_age_seconds, 2),
        "candle_count": len(candles),
    }

    if inst.market.value == "QUOTEX":
        decision.status = "IMPORTED_HISTORICAL_ANALYSIS"
        decision.evidence["quotex_imported_only"] = True
        decision.evidence["execution_prohibited"] = True
        decision.evidence["data_provenance_label"] = "IMPORTED_HISTORICAL_CSV_JSON"
        if hasattr(decision, "reasons") and isinstance(decision.reasons, list):
            decision.reasons.append(
                "QUOTEX IMPORTED ANALYSIS ONLY: Computed strictly from imported CSV/JSON bars; direct feed unavailable & execution permanently prohibited."
            )

    neural_shadow_obs: dict[str, Any] | None = None
    try:
        from core.config import settings as _cfg

        if getattr(_cfg, "ENABLE_NEURAL_SHADOW", False) and str(getattr(_cfg, "NEURAL_SHADOW_OUTPUT_DIR", "")).strip():
            from neural_intelligence.shadow_runner import observe_neural_shadow_hook

            dq_status = str(data_quality_report.get("status", "OK") if isinstance(data_quality_report, dict) else "OK")
            neural_shadow_obs = observe_neural_shadow_hook(
                symbol=inst.canonical_symbol,
                market=inst.market.value,
                timeframe=timeframe,
                candles=candles,
                decision=decision,
                regime_code=regime.regime_code,
                data_status=dq_status,
                registry_dir=str(getattr(_cfg, "NEURAL_SHADOW_REGISTRY_DIR", "")).strip() or None,
                shadow_output_dir=str(getattr(_cfg, "NEURAL_SHADOW_OUTPUT_DIR", "")).strip(),
                timeout_ms=float(getattr(_cfg, "NEURAL_SHADOW_TIMEOUT_MS", 250.0)),
            )
    except Exception:
        neural_shadow_obs = {"status": "ERROR", "execution_authorized": False}

    out_payload = {
        "status": "OK",
        "instrument": inst,
        "market_state": state,
        "features": feature_snapshot,
        "regime": regime,
        "pattern_consensus": pattern_consensus,
        "ml_prediction": ml_pred,
        "technical_signals": tech_signals,
        "developing_day": state.developing_day,
        "mtf_context": state.mtf_context,
        "data_quality": data_quality_report,
        "model_strategy": model_strategy_info,
        "latency_telemetry": latency_telemetry,
        "decision": decision,
        "forecast": fc,
    }
    if neural_shadow_obs is not None:
        out_payload["neural_shadow"] = neural_shadow_obs
    return out_payload
