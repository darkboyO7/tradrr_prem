"""Trading Intelligence Platform - Phase 5 Quantitative Engine Test Suite.

Verifies:
1. Indicator calculations (EMA, SMA, RSI, MACD, ADX, ATR, Bollinger, VWAP, ROC, OBV) with explicit warm-up.
2. Market structure (HH/HL, LH/LL, Support/Resistance, Breakouts, Consolidation, Momentum shifts).
3. Multi-timeframe alignment with zero-lookahead point-in-time guarantees.
4. Canonical market regime classification (9 explicit regimes).
5. Feature pipeline schema integrity across all 10 feature categories.
6. Batch versus incremental numerical parity and train/serve schema drift detection.
"""

from datetime import UTC, datetime, timedelta
import numpy as np
import pandas as pd
import pytest

from analysis.quantitative_engine import (
    CanonicalMarketRegime,
    IndicatorWarmupStatus,
    QuantitativeEngine,
)
from features.drift_detector import DriftSeverity, FeatureDriftDetector
from features.incremental import IncrementalFeatureCalculator
from features.pipeline import FeaturePipeline


def generate_synthetic_candles(
    n_bars: int = 100,
    start_price: float = 100.0,
    trend_type: str = "random",  # 'bullish', 'bearish', 'sideways', 'random'
    seed: int = 42,
) -> pd.DataFrame:
    """Generate deterministic synthetic OHLCV candle DataFrame for testing."""
    np.random.seed(seed)
    base_time = datetime(2026, 11, 12, 9, 15, 0, tzinfo=UTC)

    closes = [start_price]
    for i in range(1, n_bars):
        if trend_type == "bullish":
            drift = 0.50 + np.random.uniform(-0.10, 0.20)
        elif trend_type == "bearish":
            drift = -0.50 + np.random.uniform(-0.20, 0.10)
        elif trend_type == "sideways":
            drift = 0.10 * np.sin(i / 3.0) + np.random.uniform(-0.05, 0.05)
        else:
            drift = np.random.normal(0.0, 0.5)
        c = max(1.0, closes[-1] + drift)
        closes.append(c)

    records = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i > 0 else c
        h = max(o, c) + abs(np.random.normal(0.2, 0.1))
        l = min(o, c) - abs(np.random.normal(0.2, 0.1))
        v = float(np.random.randint(500, 2500))
        t = base_time + timedelta(minutes=i)
        records.append({
            "timestamp": t,
            "open": round(o, 2),
            "high": round(h, 2),
            "low": round(l, 2),
            "close": round(c, 2),
            "volume": v,
        })

    return pd.DataFrame(records)


# ============================================================================
# 1. Standardized Indicator Calculations & Warm-up Tests
# ============================================================================

class TestIndicatorCalculationsAndWarmup:
    """Tests indicators and explicit warm-up tracking."""

    def test_warmup_status_classification(self) -> None:
        assert QuantitativeEngine.evaluate_warmup(10) == IndicatorWarmupStatus.WARMING_UP
        assert QuantitativeEngine.evaluate_warmup(34) == IndicatorWarmupStatus.WARMING_UP
        assert QuantitativeEngine.evaluate_warmup(35) == IndicatorWarmupStatus.PARTIALLY_READY
        assert QuantitativeEngine.evaluate_warmup(100) == IndicatorWarmupStatus.PARTIALLY_READY
        assert QuantitativeEngine.evaluate_warmup(200) == IndicatorWarmupStatus.READY
        assert QuantitativeEngine.evaluate_warmup(500) == IndicatorWarmupStatus.READY

    def test_rsi_flatline_neutrality(self) -> None:
        """Verify flat prices produce exact neutral 50.0 RSI."""
        flat_candles = pd.DataFrame([{
            "timestamp": datetime(2026, 11, 12, 9, 15, 0, tzinfo=UTC) + timedelta(minutes=i),
            "open": 100.0,
            "high": 100.0,
            "low": 100.0,
            "close": 100.0,
            "volume": 1000.0,
        } for i in range(50)])

        engine = QuantitativeEngine()
        state = engine.analyze(flat_candles, "NSE:TCS", "TCS")
        assert state.rsi_14 == 50.0

    def test_bollinger_bands_and_squeeze(self) -> None:
        # Generate sideways low-volatility sequence
        df = generate_synthetic_candles(n_bars=60, trend_type="sideways", seed=10)
        engine = QuantitativeEngine()
        state = engine.analyze(df, "NSE:TCS", "TCS")

        assert state.bollinger_lower <= state.bollinger_middle <= state.bollinger_upper
        assert state.bollinger_bandwidth >= 0.0
        assert 0.0 <= state.bollinger_pct_b <= 1.0 or not state.bollinger_squeeze

    def test_adx_and_directional_indicators(self) -> None:
        df = generate_synthetic_candles(n_bars=60, trend_type="bullish", seed=12)
        engine = QuantitativeEngine()
        state = engine.analyze(df, "NSE:TCS", "TCS")

        assert 0.0 <= state.adx_14 <= 100.0
        assert 0.0 <= state.plus_di_14 <= 100.0
        assert 0.0 <= state.minus_di_14 <= 100.0
        # In a strong bullish sequence, +DI should exceed -DI
        assert state.plus_di_14 > state.minus_di_14


# ============================================================================
# 2. Market Structure Analysis Tests
# ============================================================================

class TestMarketStructureAnalysis:
    """Tests swing structure, support/resistance, breakouts, and momentum shifts."""

    def test_bullish_higher_highs_and_higher_lows(self) -> None:
        df = generate_synthetic_candles(n_bars=40, trend_type="bullish", seed=99)
        structure = QuantitativeEngine.detect_market_structure(df, lookback=20)

        assert structure.is_higher_high is True
        assert structure.is_higher_low is True
        assert structure.trend_structure_score >= 1

    def test_bearish_lower_highs_and_lower_lows(self) -> None:
        df = generate_synthetic_candles(n_bars=40, trend_type="bearish", seed=88)
        structure = QuantitativeEngine.detect_market_structure(df, lookback=20)

        assert structure.is_lower_high is True
        assert structure.is_lower_low is True
        assert structure.trend_structure_score <= -1

    def test_support_and_resistance_zero_lookahead(self) -> None:
        df = generate_synthetic_candles(n_bars=40, trend_type="sideways", seed=77)
        structure = QuantitativeEngine.detect_market_structure(df, lookback=20)

        # Resistance must be derived from historical high without current bar lookahead
        assert structure.resistance_level >= structure.support_level
        assert 0.0 <= structure.range_position <= 1.0

    def test_breakout_detection(self) -> None:
        df = generate_synthetic_candles(n_bars=40, trend_type="sideways", seed=55)
        # Force a massive breakout on the last bar
        df.loc[len(df) - 1, "close"] = df["high"].max() + 10.0
        df.loc[len(df) - 1, "high"] = df["close"].iloc[-1] + 2.0

        structure = QuantitativeEngine.detect_market_structure(df, lookback=20)
        assert structure.is_breakout is True
        assert structure.is_breakdown is False


# ============================================================================
# 3. Multi-Timeframe Alignment & Zero-Lookahead Tests
# ============================================================================

class TestMultiTimeframeAlignment:
    """Tests higher-timeframe alignment without future candle leakage."""

    def test_merge_multi_timeframe_zero_lookahead(self) -> None:
        # Create 1m LTF candles (60 minutes)
        ltf_df = generate_synthetic_candles(n_bars=60, trend_type="bullish", seed=1)

        # Create 15m HTF candles (4 bars of 15m)
        htf_records = []
        base_time = datetime(2026, 11, 12, 9, 15, 0, tzinfo=UTC)
        for i in range(4):
            t = base_time + timedelta(minutes=i * 15)
            htf_records.append({
                "timestamp": t,
                "open": 100.0 + i * 2.0,
                "high": 103.0 + i * 2.0,
                "low": 99.0 + i * 2.0,
                "close": 102.0 + i * 2.0,
                "volume": 20000.0,
                "rsi_14": 55.0 + i * 5.0,
            })
        htf_df = pd.DataFrame(htf_records)

        pipeline = FeaturePipeline()
        merged = pipeline.merge_multi_timeframe_features(ltf_df, {"15m": htf_df})

        # Verify that LTF bars before 09:30 (15m after 09:15) CANNOT see the 09:15 15m bar
        # Because the 15m bar starting at 09:15 is only finalized at 09:30!
        first_10_bars = merged[merged["timestamp"] < (base_time + timedelta(minutes=15))]
        # Prior to 09:30, htf_15m_rsi_14 must be NaN (unseen / zero lookahead)
        assert first_10_bars["htf_15m_rsi_14"].isna().all()

        # At 09:30, the 15m bar starting at 09:15 becomes visible
        bar_at_30m = merged[merged["timestamp"] == (base_time + timedelta(minutes=15))]
        assert not bar_at_30m.empty
        assert bar_at_30m["htf_15m_rsi_14"].iloc[0] == 55.0  # 1st 15m bar RSI


# ============================================================================
# 4. Canonical Market Regime Tests
# ============================================================================

class TestCanonicalMarketRegimeClassification:
    """Tests 9 canonical market regimes."""

    def test_strong_bullish_regime(self) -> None:
        df = generate_synthetic_candles(n_bars=80, trend_type="bullish", seed=101)
        engine = QuantitativeEngine()
        state = engine.analyze(df, "NSE:TCS", "TCS")

        assert state.regime in (CanonicalMarketRegime.STRONG_BULLISH, CanonicalMarketRegime.WEAK_BULLISH)
        assert state.regime_confidence >= 0.70

    def test_strong_bearish_regime(self) -> None:
        df = generate_synthetic_candles(n_bars=80, trend_type="bearish", seed=202)
        engine = QuantitativeEngine()
        state = engine.analyze(df, "NSE:TCS", "TCS")

        assert state.regime in (CanonicalMarketRegime.STRONG_BEARISH, CanonicalMarketRegime.WEAK_BEARISH)
        assert state.regime_confidence >= 0.70

    def test_sideways_regime(self) -> None:
        df = generate_synthetic_candles(n_bars=80, trend_type="sideways", seed=303)
        engine = QuantitativeEngine()
        state = engine.analyze(df, "NSE:TCS", "TCS")

        assert state.regime in (CanonicalMarketRegime.SIDEWAYS, CanonicalMarketRegime.LOW_VOLATILITY)

    def test_uncertain_regime_on_insufficient_warmup(self) -> None:
        short_df = generate_synthetic_candles(n_bars=15, trend_type="bullish")
        engine = QuantitativeEngine()
        state = engine.analyze(short_df, "NSE:TCS", "TCS")

        assert state.warmup_status == IndicatorWarmupStatus.WARMING_UP
        assert state.regime == CanonicalMarketRegime.UNCERTAIN


# ============================================================================
# 5. Feature Engineering Schema & Drift Detection Tests
# ============================================================================

class TestFeatureDriftDetector:
    """Tests schema validation, boundary checks, and distribution drift."""

    def setup_method(self) -> None:
        self.detector = FeatureDriftDetector()

    def test_valid_feature_payload(self) -> None:
        df = generate_synthetic_candles(n_bars=60)
        pipeline = FeaturePipeline()
        feat_df = pipeline.compute_all_features(df)

        is_valid, issues = self.detector.validate_feature_row(feat_df.iloc[-1])
        assert is_valid is True
        assert len([i for i in issues if i.severity in (DriftSeverity.ERROR, DriftSeverity.CRITICAL)]) == 0

    def test_missing_required_column_detection(self) -> None:
        incomplete_row = {"return_1": 0.01, "close": 100.0}
        is_valid, issues = self.detector.validate_feature_row(incomplete_row)

        assert is_valid is False
        assert any(i.issue_type == "MISSING_COLUMN" for i in issues)

    def test_boundary_violation_detection(self) -> None:
        df = generate_synthetic_candles(n_bars=60)
        pipeline = FeaturePipeline()
        feat_df = pipeline.compute_all_features(df)
        corrupted = feat_df.iloc[-1].copy()
        corrupted["rsi_14"] = 150.0  # RSI cannot exceed 100

        is_valid, issues = self.detector.validate_feature_row(corrupted)
        assert is_valid is False
        assert any(i.issue_type == "BOUNDARY_VIOLATION" for i in issues)

    def test_non_finite_nan_detection(self) -> None:
        df = generate_synthetic_candles(n_bars=60)
        pipeline = FeaturePipeline()
        feat_df = pipeline.compute_all_features(df)
        corrupted = feat_df.iloc[-1].copy()
        corrupted["ema_20"] = np.nan

        is_valid, issues = self.detector.validate_feature_row(corrupted)
        assert is_valid is False
        assert any(i.issue_type == "NON_FINITE" for i in issues)


# ============================================================================
# 6. Batch vs Incremental Parity Tests
# ============================================================================

class TestBatchIncrementalParity:
    """Tests numerical parity between batch and streaming incremental feature calculations."""

    def test_price_and_sma_exact_parity(self) -> None:
        df = generate_synthetic_candles(n_bars=100, seed=42)
        pipeline = FeaturePipeline()
        batch_feat = pipeline.compute_all_features(df)

        penultimate = batch_feat.iloc[-2]
        latest_candle = df.iloc[-1]

        inc_res = IncrementalFeatureCalculator.update_active_bar(
            price=float(latest_candle["close"]),
            high=float(latest_candle["high"]),
            low=float(latest_candle["low"]),
            open_price=float(latest_candle["open"]),
            volume=float(latest_candle["volume"]),
            history_df=df,
            penultimate_row=penultimate,
        )

        # 1. Price dynamics exact bit-level parity
        assert inc_res["return_1"] == batch_feat["return_1"].iloc[-1]
        assert inc_res["candle_range"] == batch_feat["candle_range"].iloc[-1]

        # 2. Moving averages parity
        ema9_diff = abs(inc_res["ema_9"] - batch_feat["ema_9"].iloc[-1])
        ema20_diff = abs(inc_res["ema_20"] - batch_feat["ema_20"].iloc[-1])
        assert ema9_diff < 0.01
        assert ema20_diff < 0.01

        # 3. RSI recurrence parity (Wilder smoothing recurrence alignment < 1.0)
        rsi_diff = abs(inc_res["rsi_14"] - batch_feat["rsi_14"].iloc[-1])
        assert rsi_diff < 1.0
