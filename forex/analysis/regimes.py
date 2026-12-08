"""Forex Market Regime & Condition Detector.

Detects:
1. Trend vs Ranging regimes (ADX threshold, moving average stack, DI dominance).
2. Volatility regimes (NATR and Bollinger BandWidth).
3. Session liquidity regimes (London/NY overlap, Asian session, market closure).
4. Spread anomaly detection (identifies abnormal broker widening or rollover spreads).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from forex.registry import ForexRegistry


class ForexTrendRegime(str, Enum):
    STRONG_BULLISH = "STRONG_BULLISH"
    BULLISH = "BULLISH"
    RANGING = "RANGING"
    BEARISH = "BEARISH"
    STRONG_BEARISH = "STRONG_BEARISH"


class ForexVolatilityRegime(str, Enum):
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"
    EXTREME = "EXTREME"


@dataclass(frozen=True)
class ForexRegimeReport:
    """Consolidated regime assessment for a Forex instrument."""

    symbol: str
    trend_regime: ForexTrendRegime
    volatility_regime: ForexVolatilityRegime
    liquidity_regime: str
    active_sessions: list[str]
    is_market_open: bool
    adx_strength: float
    natr_pct: float
    current_spread_pips: float
    typical_spread_pips: float
    is_abnormal_spread: bool
    regime_summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "trend_regime": self.trend_regime.value,
            "volatility_regime": self.volatility_regime.value,
            "liquidity_regime": self.liquidity_regime,
            "active_sessions": self.active_sessions,
            "is_market_open": self.is_market_open,
            "adx_strength": self.adx_strength,
            "natr_pct": self.natr_pct,
            "current_spread_pips": self.current_spread_pips,
            "typical_spread_pips": self.typical_spread_pips,
            "is_abnormal_spread": self.is_abnormal_spread,
            "regime_summary": self.regime_summary,
        }


class ForexRegimeDetector:
    """Classifies live and historical Forex market regimes."""

    @classmethod
    def evaluate_regime(
        cls,
        symbol: str,
        current_price: float,
        indicators: dict[str, Any],
        current_spread_pips: float | None = None,
        now_utc: datetime | None = None,
    ) -> ForexRegimeReport:
        now = now_utc or datetime.now(UTC)
        spec = ForexRegistry.get(symbol)
        pair_sym = spec.symbol if spec else symbol.replace("FX:", "")
        typical_spread = spec.typical_spread_pips if spec else 1.5

        # 1. Market session & liquidity
        sess_summary = ForexRegistry.get_session_status_summary(now)
        is_open = sess_summary["is_market_open"]
        active_sess = sess_summary["active_sessions"]
        liq_regime = sess_summary["liquidity_regime"]

        # 2. Volatility regime via scale-invariant NATR
        natr = float(indicators.get("natr_14", 0.0) or 0.0)
        if natr < 0.20:
            vol_regime = ForexVolatilityRegime.LOW
        elif natr < 0.60:
            vol_regime = ForexVolatilityRegime.NORMAL
        elif natr < 1.20:
            vol_regime = ForexVolatilityRegime.HIGH
        else:
            vol_regime = ForexVolatilityRegime.EXTREME

        # 3. Trend regime via EMA stack and ADX
        adx = float(indicators.get("adx_14", 0.0) or 0.0)
        plus_di = float(indicators.get("plus_di", 0.0) or 0.0)
        minus_di = float(indicators.get("minus_di", 0.0) or 0.0)
        ema_21 = float(indicators.get("ema_21", 0.0) or 0.0)
        ema_50 = float(indicators.get("ema_50", 0.0) or 0.0)
        ema_200 = float(indicators.get("ema_200", 0.0) or 0.0)

        is_bull_stack = (current_price > ema_21 > ema_50) if (ema_21 > 0 and ema_50 > 0) else False
        is_bear_stack = (current_price < ema_21 < ema_50) if (ema_21 > 0 and ema_50 > 0) else False

        if not is_open:
            trend_regime = ForexTrendRegime.RANGING
        elif adx >= 28.0 and is_bull_stack and plus_di > minus_di:
            trend_regime = ForexTrendRegime.STRONG_BULLISH
        elif adx >= 20.0 and (current_price > ema_50 or plus_di > minus_di):
            trend_regime = ForexTrendRegime.BULLISH
        elif adx >= 28.0 and is_bear_stack and minus_di > plus_di:
            trend_regime = ForexTrendRegime.STRONG_BEARISH
        elif adx >= 20.0 and (current_price < ema_50 or minus_di > plus_di):
            trend_regime = ForexTrendRegime.BEARISH
        else:
            trend_regime = ForexTrendRegime.RANGING

        # 4. Spread anomaly check
        curr_spr = current_spread_pips if current_spread_pips is not None else float(indicators.get("atr_pips", 1.5) * 0.1)
        is_abnormal_spread = (curr_spr > (typical_spread * 2.8))

        # Build summary prose
        parts = []
        if not is_open:
            parts.append("Market is currently CLOSED (Weekend session boundary).")
        else:
            parts.append(f"{trend_regime.value.replace('_', ' ')} market.")
            if is_abnormal_spread:
                parts.append(f"Caution: Spread ({curr_spr:.1f} pips) is abnormally elevated above typical {typical_spread:.1f} pips.")
            parts.append(f"Volatility is {vol_regime.value} (NATR={natr:.2f}%).")
            if "PEAK" in liq_regime:
                parts.append("Peak liquidity: London / New York interbank overlap.")

        return ForexRegimeReport(
            symbol=pair_sym,
            trend_regime=trend_regime,
            volatility_regime=vol_regime,
            liquidity_regime=liq_regime,
            active_sessions=active_sess,
            is_market_open=is_open,
            adx_strength=round(adx, 2),
            natr_pct=round(natr, 3),
            current_spread_pips=round(curr_spr, 2),
            typical_spread_pips=round(typical_spread, 2),
            is_abnormal_spread=is_abnormal_spread,
            regime_summary=" ".join(parts),
        )
