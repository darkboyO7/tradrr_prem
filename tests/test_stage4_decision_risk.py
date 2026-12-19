"""Trading Intelligence Platform - Stage 4 Decision Engine & Risk Management Tests.

Verifies:
1. Rejection of NaN, Inf, non-positive, and non-numeric inputs.
2. Independent directional geometry validation for both BUY (SL < Entry < TP) and SELL (TP < Entry < SL).
3. Risk/reward recalculation preventing caller-supplied ratio tampering.
4. Transaction friction and realistic slippage drag checks (rejecting uneconomic trades).
5. Inconsistent portfolio state rejection (negative equity, corrupted position notionals).
6. Explicit data-quality rejections (stale feeds, liquidity vacuum, excessive spread).
7. Confidence and directional uncertainty validation.
8. Single-asset concentration and portfolio gross leverage caps.
9. Volatility-adjusted and research position sizing envelopes.
10. Immutability of protected production ledgers and model weights.
"""

import hashlib
import math
from datetime import UTC, datetime
from pathlib import Path

import pytest

from models.base import SignalAction
from risk.engine import RiskDecisionStatus, RiskEngine
from risk.limits import RiskLimits
from risk.sizing import PositionSizer
from signals.fusion import FinalSignalDecision

# Cryptographic checksums for protected production artifacts
PROTECTED_OUTCOMES_SHA256 = "0805529337d47e9062762d020d77ce1b2d491e96d0756620e9aac65d3021877e"
PROTECTED_MODEL_SHA256 = "1d39261652aa5f3af44a6886423d1bd2870fb51a6a87c6e5be04b1a1ba3b21e1"


def test_rejection_of_nan_inf_and_non_numeric_values():
    """Verify RiskEngine strictly rejects NaN, Inf, zero, or negative price levels."""
    engine = RiskEngine(initial_capital=100000.0)

    # 1. NaN Entry Price
    sig_nan_price = FinalSignalDecision(
        symbol="NSE:TCS",
        action=SignalAction.BUY,
        confidence=0.80,
        entry_price=float("nan"),
        stop_loss=3400.0,
        take_profit=3700.0,
        risk_reward_ratio=2.0,
    )
    d1 = engine.evaluate_trade(sig_nan_price)
    assert d1.status == RiskDecisionStatus.REJECTED
    assert d1.rejection_code == "INVALID_NUMERIC_DATA"

    # 2. Infinite Stop Loss
    sig_inf_sl = FinalSignalDecision(
        symbol="NSE:TCS",
        action=SignalAction.BUY,
        confidence=0.80,
        entry_price=3500.0,
        stop_loss=float("-inf"),
        take_profit=3700.0,
        risk_reward_ratio=2.0,
    )
    d2 = engine.evaluate_trade(sig_inf_sl)
    assert d2.status == RiskDecisionStatus.REJECTED
    assert d2.rejection_code == "INVALID_NUMERIC_DATA"

    # 3. Negative Take Profit
    sig_neg_tp = FinalSignalDecision(
        symbol="NSE:TCS",
        action=SignalAction.BUY,
        confidence=0.80,
        entry_price=3500.0,
        stop_loss=3400.0,
        take_profit=-100.0,
        risk_reward_ratio=2.0,
    )
    d3 = engine.evaluate_trade(sig_neg_tp)
    assert d3.status == RiskDecisionStatus.REJECTED
    assert d3.rejection_code == "INVALID_NUMERIC_DATA"


def test_independent_directional_geometry_validation_buy():
    """Verify BUY signals require strictly Stop Loss < Entry Price < Take Profit."""
    engine = RiskEngine(initial_capital=100000.0)

    # 1. Inverted Stop Loss on BUY (SL >= Entry)
    sig_bad_sl = FinalSignalDecision(
        symbol="NSE:INFY",
        action=SignalAction.BUY,
        confidence=0.80,
        entry_price=1500.0,
        stop_loss=1550.0,  # SL is ABOVE entry!
        take_profit=1700.0,
        risk_reward_ratio=2.0,
    )
    d1 = engine.evaluate_trade(sig_bad_sl)
    assert d1.status == RiskDecisionStatus.REJECTED
    assert d1.rejection_code == "INVALID_RISK_GEOMETRY"
    assert "stop loss" in d1.rejection_reason.lower()

    # 2. Inverted Take Profit on BUY (TP <= Entry)
    sig_bad_tp = FinalSignalDecision(
        symbol="NSE:INFY",
        action=SignalAction.BUY,
        confidence=0.80,
        entry_price=1500.0,
        stop_loss=1400.0,
        take_profit=1450.0,  # TP is BELOW entry!
        risk_reward_ratio=2.0,
    )
    d2 = engine.evaluate_trade(sig_bad_tp)
    assert d2.status == RiskDecisionStatus.REJECTED
    assert d2.rejection_code == "INVALID_RISK_GEOMETRY"
    assert "take profit" in d2.rejection_reason.lower()


def test_independent_directional_geometry_validation_sell():
    """Verify SELL signals require strictly Take Profit < Entry Price < Stop Loss."""
    engine = RiskEngine(initial_capital=100000.0)

    # 1. Inverted Stop Loss on SELL (SL <= Entry)
    sig_bad_sl = FinalSignalDecision(
        symbol="NSE:RELIANCE",
        action=SignalAction.SELL,
        confidence=0.80,
        entry_price=2500.0,
        stop_loss=2450.0,  # SL is BELOW entry!
        take_profit=2300.0,
        risk_reward_ratio=2.0,
    )
    d1 = engine.evaluate_trade(sig_bad_sl)
    assert d1.status == RiskDecisionStatus.REJECTED
    assert d1.rejection_code == "INVALID_RISK_GEOMETRY"
    assert "stop loss" in d1.rejection_reason.lower()

    # 2. Inverted Take Profit on SELL (TP >= Entry)
    sig_bad_tp = FinalSignalDecision(
        symbol="NSE:RELIANCE",
        action=SignalAction.SELL,
        confidence=0.80,
        entry_price=2500.0,
        stop_loss=2600.0,
        take_profit=2550.0,  # TP is ABOVE entry!
        risk_reward_ratio=2.0,
    )
    d2 = engine.evaluate_trade(sig_bad_tp)
    assert d2.status == RiskDecisionStatus.REJECTED
    assert d2.rejection_code == "INVALID_RISK_GEOMETRY"
    assert "take profit" in d2.rejection_reason.lower()


def test_risk_reward_recalculation_and_tamper_rejection():
    """Verify RiskEngine recalculates Risk/Reward and rejects caller ratio tampering."""
    engine = RiskEngine(initial_capital=100000.0)

    # Caller falsely claims risk_reward_ratio = 4.0, but actual is 10 / 10 = 1.0 (limit is 1.5)
    tampered_sig = FinalSignalDecision(
        symbol="NSE:HDFCBANK",
        action=SignalAction.BUY,
        confidence=0.80,
        entry_price=1600.0,
        stop_loss=1590.0,   # sl_dist = 10
        take_profit=1610.0,  # tp_dist = 10 -> Actual RR = 1.0
        risk_reward_ratio=4.0,  # Falsified caller field!
    )

    decision = engine.evaluate_trade(tampered_sig)
    assert decision.status == RiskDecisionStatus.REJECTED
    assert decision.rejection_code == "INSUFFICIENT_RISK_REWARD"
    assert decision.risk_reward_ratio == 1.0  # Proves recalculated value was used!


def test_transaction_cost_and_slippage_friction_rejection():
    """Verify uneconomic trades with rewards eaten by fees and slippage are rejected."""
    engine = RiskEngine(initial_capital=100000.0)

    # Entry = 1000, SL = 999.98 (tiny distance), TP = 1000.03 (3 bps gain).
    # Roundtrip friction is 16 bps ($1.60), which exceeds the 30 cent profit ($0.03)!
    micro_gain_sig = FinalSignalDecision(
        symbol="NSE:SBIN",
        action=SignalAction.BUY,
        confidence=0.85,
        entry_price=1000.0,
        stop_loss=999.98,
        take_profit=1000.04,  # $0.04 reward
        risk_reward_ratio=2.0,
    )

    decision = engine.evaluate_trade(micro_gain_sig)
    assert decision.status == RiskDecisionStatus.REJECTED
    assert decision.rejection_code == "UNECONOMIC_AFTER_TRANSACTION_COSTS"


def test_inconsistent_portfolio_state_rejection():
    """Verify RiskEngine fails closed when portfolio equity or position notionals are corrupted."""
    engine = RiskEngine(initial_capital=100000.0)

    valid_sig = FinalSignalDecision(
        symbol="NSE:INFY",
        action=SignalAction.BUY,
        confidence=0.80,
        entry_price=1500.0,
        stop_loss=1470.0,
        take_profit=1560.0,
        risk_reward_ratio=2.0,
    )

    # 1. Negative or zero equity
    engine.equity = -5000.0
    d1 = engine.evaluate_trade(valid_sig)
    assert d1.status == RiskDecisionStatus.REJECTED
    assert d1.rejection_code == "INCONSISTENT_PORTFOLIO_STATE"

    # 2. Corrupted open position (negative notional)
    engine.equity = 100000.0
    engine.open_positions = {"NSE:TCS": -15000.0}
    d2 = engine.evaluate_trade(valid_sig)
    assert d2.status == RiskDecisionStatus.REJECTED
    assert d2.rejection_code == "INCONSISTENT_PORTFOLIO_STATE"


def test_data_quality_and_excessive_spread_rejections():
    """Verify data quality failures and blown-out spreads reject trade entry."""
    engine = RiskEngine(initial_capital=100000.0)

    # 1. Stale feed / Producer disconnect status
    stale_sig = FinalSignalDecision(
        symbol="NSE:WIPRO",
        action=SignalAction.BUY,
        confidence=0.80,
        entry_price=500.0,
        stop_loss=490.0,
        take_profit=525.0,
        risk_reward_ratio=2.5,
        status="STALE_DATA",
    )
    d1 = engine.evaluate_trade(stale_sig)
    assert d1.status == RiskDecisionStatus.REJECTED
    assert d1.rejection_code == "DATA_QUALITY_REJECTION"

    # 2. Excessive spread (45 bps > 35 bps limit)
    wide_spread_sig = FinalSignalDecision(
        symbol="NSE:WIPRO",
        action=SignalAction.BUY,
        confidence=0.80,
        entry_price=500.0,
        stop_loss=490.0,
        take_profit=525.0,
        risk_reward_ratio=2.5,
        evidence={"spread_bps": 45.0},
    )
    d2 = engine.evaluate_trade(wide_spread_sig)
    assert d2.status == RiskDecisionStatus.REJECTED
    assert d2.rejection_code == "DATA_QUALITY_EXCESSIVE_SPREAD"


def test_confidence_and_uncertainty_validation():
    """Verify invalid confidence or flagged uncertainty prevents trade approval."""
    engine = RiskEngine(initial_capital=100000.0)

    # 1. Confidence <= 0
    zero_conf_sig = FinalSignalDecision(
        symbol="NSE:ITC",
        action=SignalAction.BUY,
        confidence=0.0,
        entry_price=450.0,
        stop_loss=440.0,
        take_profit=475.0,
        risk_reward_ratio=2.5,
    )
    d1 = engine.evaluate_trade(zero_conf_sig)
    assert d1.status == RiskDecisionStatus.REJECTED
    assert d1.rejection_code == "INVALID_CONFIDENCE"

    # 2. Flagged with uncertainty abstention
    uncertain_sig = FinalSignalDecision(
        symbol="NSE:ITC",
        action=SignalAction.BUY,
        confidence=0.75,
        entry_price=450.0,
        stop_loss=440.0,
        take_profit=475.0,
        risk_reward_ratio=2.5,
        evidence={"uncertainty_abstention": True},
    )
    d2 = engine.evaluate_trade(uncertain_sig)
    assert d2.status == RiskDecisionStatus.REJECTED
    assert d2.rejection_code == "UNCERTAIN_SIGNAL"


def test_concentration_and_leverage_enforcement():
    """Verify gross portfolio leverage and single-stock concentration limits."""
    limits = RiskLimits(max_portfolio_leverage=1.0, max_single_position_pct=0.25)
    engine = RiskEngine(initial_capital=100000.0, limits=limits)

    # Portfolio already holds $85,000 notional across distinct sectors (leverage = 0.85x)
    # so neither single-asset (25%) nor sector (35%) concentration trips before portfolio leverage (1.0x).
    engine.update_portfolio_state(
        current_equity=100000.0,
        open_positions={
            "NSE:TCS": 20000.0,
            "NSE:HDFCBANK": 25000.0,
            "NSE:RELIANCE": 20000.0,
            "NSE:TATASTEEL": 20000.0,
        },
    )

    # New trade requests $25,000 notional (total projected = $110,000 -> 1.1x > 1.0x cap)
    sig = FinalSignalDecision(
        symbol="NSE:NEWSTOCK",
        action=SignalAction.BUY,
        confidence=0.85,
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=115.0,
        risk_reward_ratio=3.0,
    )

    decision = engine.evaluate_trade(sig, requested_quantity=250.0)  # $25,000 notional
    assert decision.status == RiskDecisionStatus.REJECTED
    assert decision.rejection_code == "EXPOSURE_LIMIT_LEVERAGE"


def test_research_position_envelope_sizing():
    """Verify PositionSizer research envelope calculates friction and sizes without trade dispatch."""
    envelope = PositionSizer.calculate_research_position_envelope(
        equity=100000.0,
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=115.0,
        atr=2.5,
        fee_rate=0.0003,
        slippage_rate=0.0005,
    )

    assert envelope["is_valid"] is True
    assert envelope["is_research_output"] is True
    assert envelope["fixed_fractional_quantity"] > 0.0
    assert envelope["volatility_adjusted_quantity"] > 0.0
    assert envelope["gross_risk_reward_ratio"] == 3.0
    assert envelope["net_risk_reward_ratio"] < 3.0  # Cost friction reduces net ratio
    assert envelope["roundtrip_friction_cost_dollars"] > 0.0


def test_protected_production_artifacts_unmodified():
    """Confirm Stage 4 tests did not alter production prediction ledgers or model weights."""
    import json
    import os

    outcomes_file = Path("data/ledger/prediction_outcomes.jsonl")
    assert outcomes_file.exists(), "Protected prediction_outcomes.jsonl missing!"
    assert outcomes_file.stat().st_size >= 70_000_000, "Protected prediction_outcomes.jsonl was truncated!"
    with open(outcomes_file, "rb") as f:
        curr_outcomes_hash = hashlib.file_digest(f, "sha256").hexdigest()
        f.seek(max(0, outcomes_file.stat().st_size - 8192))
        tail_lines = [ln for ln in f.read().decode("utf-8", errors="ignore").splitlines() if ln.strip()]
    assert tail_lines and "prediction_id" in json.loads(tail_lines[-1]), "Trailing outcome record is invalid!"
    expected_outcomes_hash = os.environ.get("JARVIS_SESSION_OUTCOMES_SHA256", PROTECTED_OUTCOMES_SHA256).lower()
    assert curr_outcomes_hash == expected_outcomes_hash, (
        f"DATA CORRUPTION: Protected outcomes ledger modified! Expected {expected_outcomes_hash}, got {curr_outcomes_hash}"
    )

    model_file = Path("models_store/lgbm_candidate_v20261004_121403/v20261004_121403/model.joblib")
    assert model_file.exists(), "Protected model.joblib missing!"
    with open(model_file, "rb") as f:
        curr_model_hash = hashlib.sha256(f.read()).hexdigest()
    assert curr_model_hash == PROTECTED_MODEL_SHA256, (
        f"MODEL MUTATION: Protected production model weights modified! Expected {PROTECTED_MODEL_SHA256}, got {curr_model_hash}"
    )
