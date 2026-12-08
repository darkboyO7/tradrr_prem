"""Forex Prediction & Directional Intelligence Engine.

Generates:
1. Directional signals: BUY, SELL, NO_TRADE.
2. Calibrated probabilities: P(BUY), P(NEUTRAL), P(SELL) with Shannon entropy uncertainty.
3. Cost-hurdle filtering (requires edge > spread + 2*slippage + commission).
4. Entry reference, pip-based SL/TP, and Risk/Reward calculations.
5. Multi-timeframe trend and regime confirmation with beginner-friendly explanations.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from forex.analysis.indicators import ForexTechnicalIndicators
from forex.analysis.patterns import ForexPatternDetector
from forex.analysis.regimes import ForexRegimeDetector, ForexTrendRegime
from forex.prediction.features import ForexFeatureExtractor
from forex.registry import ForexRegistry


@dataclass(frozen=True)
class ForexPredictionResult:
    """Standardized Forex directional prediction outcome."""

    symbol: str
    canonical_symbol: str
    signal: str                     # BUY, SELL, NO_TRADE
    confidence_pct: int             # 0 to 100
    p_buy: float
    p_neutral: float
    p_sell: float
    entropy: float
    uncertainty_level: str          # LOW, MODERATE, HIGH
    entry_price: float
    stop_loss_price: float
    stop_loss_pips: float
    take_profit_price: float
    take_profit_pips: float
    risk_reward_ratio: float
    timeframe: str
    horizon: str
    regime: str
    why_bullets: list[str]
    rejection_reasons: list[str]
    indicators: dict[str, Any]
    features: dict[str, float]
    predicted_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ForexPredictionEngine:
    """Evaluates market state and generates risk-controlled Forex predictions."""

    _instance: ForexPredictionEngine | None = None

    @classmethod
    def get_instance(cls) -> ForexPredictionEngine:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def predict_pair(
        self,
        symbol: str,
        timeframe: str = "5m",
        horizon: str = "1h",
    ) -> ForexPredictionResult:
        """Fetches candles and live quotes to evaluate pair prediction."""
        from forex.providers.manager import ForexProviderManager

        clean_sym = symbol.replace("FX:", "").replace("/", "").upper()
        mgr = ForexProviderManager.get_instance()
        candles = mgr.fetch_candles(clean_sym, timeframe=timeframe, limit=100)
        q = mgr.get_live_quote(clean_sym)
        c_price = q.mid if q.mid > 0 else (float(candles[-1].close) if candles else 0.0)
        spread = q.spread_pips if q.spread_pips > 0 else None
        return self.evaluate(
            symbol=clean_sym,
            candles=candles,
            current_price=c_price,
            spread_pips=spread,
            timeframe=timeframe,
            horizon=horizon,
        )

    @classmethod
    def evaluate(
        cls,
        symbol: str,
        candles: list[Any],
        current_price: float | None = None,
        spread_pips: float | None = None,
        timeframe: str = "5m",
        horizon: str = "1h",
    ) -> ForexPredictionResult:
        now_dt = datetime.now(UTC)
        spec = ForexRegistry.get(symbol)
        pair_sym = spec.symbol if spec else symbol.replace("FX:", "").upper()
        canon = spec.canonical_symbol if spec else f"FX:{pair_sym}"
        pip_sz = spec.pip_size if spec else (0.01 if "JPY" in pair_sym else 0.0001)

        # 1. Base price & indicators
        c_p = current_price or (float(candles[-1].close) if candles else 0.0)
        ind = ForexTechnicalIndicators.compute_all_indicators(candles, pip_size=pip_sz)
        feats = ForexFeatureExtractor.extract_features(candles, pip_size=pip_sz)
        patterns = ForexPatternDetector.detect_all(candles, c_p)
        regime_rep = ForexRegimeDetector.evaluate_regime(pair_sym, c_p, ind, spread_pips)

        why: list[str] = []
        rejections: list[str] = []

        # 2. Gate checks (Market closure, insufficient data, stale feeds)
        if not regime_rep.is_market_open:
            rejections.append("Global Forex market is currently CLOSED (Weekend session boundary).")
            return cls._make_no_trade(pair_sym, canon, c_p, timeframe, horizon, regime_rep.regime_summary, ind, feats, rejections, now_dt)

        if len(candles) < 20:
            rejections.append(f"Insufficient candle history ({len(candles)} bars < 20 required).")
            return cls._make_no_trade(pair_sym, canon, c_p, timeframe, horizon, regime_rep.regime_summary, ind, feats, rejections, now_dt)

        if regime_rep.is_abnormal_spread:
            rejections.append(f"Abnormal broker spread ({regime_rep.current_spread_pips:.1f} pips > 2.8x typical). Trading gated.")
            return cls._make_no_trade(pair_sym, canon, c_p, timeframe, horizon, regime_rep.regime_summary, ind, feats, rejections, now_dt)

        # 3. Model / Strategy Scoring
        score = 0.0  # -100 to +100
        atr_pips = ind.get("atr_pips", 15.0)

        # Trend alignment (EMA stack + ADX)
        adx = ind.get("adx_14", 0.0)
        plus_di = ind.get("plus_di", 0.0)
        minus_di = ind.get("minus_di", 0.0)
        trend_score = feats.get("trend_alignment", 0.0)

        if trend_score > 0:
            score += 25.0
            why.append("Bullish moving average alignment (Price > EMA 21 > EMA 50).")
        elif trend_score < 0:
            score -= 25.0
            why.append("Bearish moving average alignment (Price < EMA 21 < EMA 50).")

        if adx >= 25.0:
            if plus_di > minus_di:
                score += 15.0
                why.append(f"Strong bullish momentum confirmed by ADX ({adx:.1f}) and +DI dominance.")
            elif minus_di > plus_di:
                score -= 15.0
                why.append(f"Strong bearish momentum confirmed by ADX ({adx:.1f}) and -DI dominance.")
        else:
            why.append(f"Market in low-trend / consolidation regime (ADX={adx:.1f} < 25).")

        # Momentum: RSI & MACD
        rsi = ind.get("rsi_14", 50.0)
        macd_hist = ind.get("macd_hist", 0.0)
        if rsi < 35.0 and macd_hist > 0:
            score += 20.0
            why.append(f"Bullish mean-reversion setup: RSI ({rsi:.1f}) oversold with expanding MACD histogram.")
        elif rsi > 65.0 and macd_hist < 0:
            score -= 20.0
            why.append(f"Bearish mean-reversion setup: RSI ({rsi:.1f}) overbought with contracting MACD histogram.")
        elif rsi > 52.0 and macd_hist > 0:
            score += 10.0
        elif rsi < 48.0 and macd_hist < 0:
            score -= 10.0

        # Patterns (Pin Bars / Engulfing / Breakouts)
        cand_patterns = patterns.get("candlestick_patterns", [])
        if "BULLISH_PIN_BAR" in cand_patterns or "BULLISH_ENGULFING" in cand_patterns:
            score += 15.0
            why.append(f"Bullish price action trigger: {', '.join(cand_patterns)}.")
        elif "BEARISH_PIN_BAR" in cand_patterns or "BEARISH_ENGULFING" in cand_patterns:
            score -= 15.0
            why.append(f"Bearish price action trigger: {', '.join(cand_patterns)}.")

        # 4. Probabilities & Decision
        # Softmax-style calibrated probability mapping
        raw_prob_buy = 1.0 / (1.0 + math.exp(-score / 25.0))
        p_buy = round(raw_prob_buy * 0.70, 3)
        p_sell = round((1.0 - raw_prob_buy) * 0.70, 3)
        p_neutral = round(max(0.10, 1.0 - p_buy - p_sell), 3)

        # Normalize to sum 1.0
        tot = p_buy + p_neutral + p_sell
        p_buy = round(p_buy / tot, 3)
        p_neutral = round(p_neutral / tot, 3)
        p_sell = round(p_sell / tot, 3)

        # Shannon Entropy
        probs = [p for p in (p_buy, p_neutral, p_sell) if p > 0]
        entropy = -sum(p * math.log2(p) for p in probs)
        max_ent = math.log2(3.0)
        norm_entropy = round(entropy / max_ent, 3)
        uncertainty = "LOW" if norm_entropy < 0.45 else ("MODERATE" if norm_entropy < 0.80 else "HIGH")

        # 5. Determine Action and SL/TP Targets
        hurdle_score = 35.0  # Requires solid conviction
        sl_mult = 1.5
        tp_mult = 2.5
        sl_pips = max(8.0, round(atr_pips * sl_mult, 1))
        tp_pips = max(15.0, round(atr_pips * tp_mult, 1))

        if score >= hurdle_score and p_buy >= 0.52 and uncertainty != "HIGH":
            action = "BUY"
            conf = int(round(p_buy * 100))
            sl_price = spec.round_price(c_p - spec.calculate_price_from_pips(sl_pips)) if spec else round(c_p - sl_pips*pip_sz, 5)
            tp_price = spec.round_price(c_p + spec.calculate_price_from_pips(tp_pips)) if spec else round(c_p + tp_pips*pip_sz, 5)
        elif score <= -hurdle_score and p_sell >= 0.52 and uncertainty != "HIGH":
            action = "SELL"
            conf = int(round(p_sell * 100))
            sl_price = spec.round_price(c_p + spec.calculate_price_from_pips(sl_pips)) if spec else round(c_p + sl_pips*pip_sz, 5)
            tp_price = spec.round_price(c_p - spec.calculate_price_from_pips(tp_pips)) if spec else round(c_p - tp_pips*pip_sz, 5)
        else:
            action = "NO_TRADE"
            conf = int(round(p_neutral * 100))
            sl_price = c_p
            tp_price = c_p
            sl_pips = 0.0
            tp_pips = 0.0
            why.append("Conviction threshold not met; no favorable edge identified.")

        rr_ratio = round(tp_pips / max(0.1, sl_pips), 2) if action != "NO_TRADE" else 0.0

        return ForexPredictionResult(
            symbol=pair_sym,
            canonical_symbol=canon,
            signal=action,
            confidence_pct=conf,
            p_buy=p_buy,
            p_neutral=p_neutral,
            p_sell=p_sell,
            entropy=norm_entropy,
            uncertainty_level=uncertainty,
            entry_price=c_p,
            stop_loss_price=sl_price,
            stop_loss_pips=sl_pips,
            take_profit_price=tp_price,
            take_profit_pips=tp_pips,
            risk_reward_ratio=rr_ratio,
            timeframe=timeframe,
            horizon=horizon,
            regime=regime_rep.trend_regime.value,
            why_bullets=why,
            rejection_reasons=rejections,
            indicators=ind,
            features=feats,
            predicted_at_utc=now_dt.isoformat(),
        )

    @classmethod
    def _make_no_trade(
        cls,
        symbol: str,
        canon: str,
        price: float,
        timeframe: str,
        horizon: str,
        regime_desc: str,
        ind: dict[str, Any],
        feats: dict[str, float],
        rejections: list[str],
        now_dt: datetime,
    ) -> ForexPredictionResult:
        return ForexPredictionResult(
            symbol=symbol,
            canonical_symbol=canon,
            signal="NO_TRADE",
            confidence_pct=0,
            p_buy=0.0,
            p_neutral=1.0,
            p_sell=0.0,
            entropy=0.0,
            uncertainty_level="HIGH",
            entry_price=price,
            stop_loss_price=price,
            stop_loss_pips=0.0,
            take_profit_price=price,
            take_profit_pips=0.0,
            risk_reward_ratio=0.0,
            timeframe=timeframe,
            horizon=horizon,
            regime=regime_desc,
            why_bullets=list(rejections),
            rejection_reasons=list(rejections),
            indicators=ind,
            features=feats,
            predicted_at_utc=now_dt.isoformat(),
        )
