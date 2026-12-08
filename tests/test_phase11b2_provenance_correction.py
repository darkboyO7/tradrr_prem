"""Trading Intelligence Platform — Phase 11B.2 DualMind Provenance Correction Test Suite.

Authoritative verification suite for DEF-11B-01 remediation:
1. Genuine successful LLM inference produces LLM_CRITIQUE.
2. Heuristic execution produces HEURISTIC_CRITIQUE with truthful telemetry.
3. Heuristic payload containing forged nonzero token counts cannot become LLM provenance.
4. Heuristic payload containing a fake model name cannot become LLM provenance.
5. Heuristic payload containing fake inference-round counts cannot become LLM provenance.
6. Missing provenance fails closed to CRITIQUE_UNAVAILABLE.
7. Malformed provenance fails closed to CRITIQUE_UNAVAILABLE.
8. Contradictory provenance fails closed to CRITIQUE_UNAVAILABLE.
9. Failed LLM invocation does not produce LLM_CRITIQUE.
10. LLM timeout does not produce LLM_CRITIQUE.
11. Bridge unavailability produces CRITIQUE_UNAVAILABLE.
12. Existing bridge and critique consumers remain compatible.
13. UI correctly renders all three provenance states (badge text and styles).
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PySide6.QtWidgets import QApplication

from bridge.schemas import (
    CritiqueRecommendationEnum,
    DualMindCritiqueResponseV1,
    ModelDebateTelemetryV1,
)
from desktop.main_window import TradingIntelligenceDesktopWindow
from desktop.service_controller import DesktopServiceController

# Import DualMind modules safely
sys.path.insert(0, "D:/DualMind")
from integrations.jarvis_schemas import JarvisIntelligenceRequestV1, SignalActionEnum
from intelligence.critique_engine import DualMindCritiqueEngine


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    return app


def _create_mock_window() -> TradingIntelligenceDesktopWindow:
    mock_ctrl = MagicMock(spec=DesktopServiceController)
    return TradingIntelligenceDesktopWindow(controller=mock_ctrl, auto_start_workers=False)


def _make_dummy_request() -> JarvisIntelligenceRequestV1:
    from integrations.jarvis_schemas import (
        AssetClassEnum,
        DataFreshnessStatusEnum,
        InstrumentIdentityV1,
        MarketProvenanceV1,
        MarketSessionPhaseEnum,
        MarketTypeEnum,
        QuantitativeMarketStateV1,
        QuantPredictionProposalV1,
        TemporalContextV1,
    )
    now = datetime.now(UTC)
    return JarvisIntelligenceRequestV1(
        schema_version="2.0.0",
        request_id="test-req-11b2",
        instrument=InstrumentIdentityV1(
            symbol="INFY",
            canonical_symbol="NSE:INFY",
            market=MarketTypeEnum.NSE,
            asset_class=AssetClassEnum.EQUITY,
            quote_currency="INR",
            lot_size=1,
            tick_size=0.05,
        ),
        temporal_context=TemporalContextV1(
            timestamp_utc=now,
            exchange_local_time=now.isoformat(),
            session_phase=MarketSessionPhaseEnum.REGULAR,
            source_candle_interval="5m",
            prediction_horizon="15m",
            horizon_bars=3,
        ),
        provenance=MarketProvenanceV1(
            source_provider="nse_direct",
            data_freshness_status=DataFreshnessStatusEnum.LIVE_VERIFIED,
            data_age_seconds=0.1,
            is_live_verified=True,
            feed_state="ACTIVE",
        ),
        market_state=QuantitativeMarketStateV1(
            last_price=1850.0,
            bid_price=1849.95,
            ask_price=1850.05,
            spread_bps=0.5,
            volume_24h=1000000.0,
            atr_14=12.5,
            volatility_pct=15.0,
            trend_regime="BULLISH_EXPANSION",
            volatility_regime="NORMAL",
            vwap_distance_pct=0.2,
            relative_volume_20=1.1,
        ),
        quantitative_proposal=QuantPredictionProposalV1(
            model_version="lgbm_champion_v1.0.0",
            feature_pipeline_version="v1.2",
            action=SignalActionEnum.BUY,
            buy_probability=0.75,
            sell_probability=0.05,
            no_trade_probability=0.20,
            composite_confidence=0.78,
            epistemic_uncertainty=0.15,
            entry_price=1850.0,
            stop_loss_price=1835.0,
            take_profit_price=1880.0,
            risk_reward_ratio=2.0,
            expected_friction_bps=6.0,
            break_even_win_rate_pct=33.3,
        ),
        contributing_evidence=[],
        client_timeout_ms=3000,
    )


class TestDualMindProvenanceCorrection:
    """Rigorous scenario verification for DEF-11B-01 remediation."""

    # Scenario 1: Genuine successful LLM inference produces LLM_CRITIQUE
    def test_01_genuine_successful_llm_inference_produces_llm_critique(self, qapp: QApplication) -> None:
        win = _create_mock_window()
        payload = {
            "symbol": "TCS",
            "provenance": "LLM_CRITIQUE",
            "is_llm_execution": True,
            "telemetry": {
                "tokens_consumed": 1820,
                "rounds_executed": 2,
                "primary_model_id": "deepseek-r1:14b",
                "critic_model_id": "qwen2.5:14b",
                "provenance": "LLM_CRITIQUE",
                "is_llm_execution": True,
            },
            "critique": {
                "verdict": "ADVISORY_CONFIRMED",
                "recommendation": "SUPPORT",
                "advisory_sizing_multiplier": 1.10,
                "provenance": "LLM_CRITIQUE",
            },
            "integration_status": {"bridge_active": True, "circuit_breaker_status": "CLOSED (NORMAL)"},
        }
        win._populate_dualmind_critique_screen(payload)
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: LLM_CRITIQUE]"
        assert "D8B4FE" in win.lbl_dm_provenance.styleSheet() or "3B0764" in win.lbl_dm_provenance.styleSheet()

    # Scenario 2: Heuristic execution produces HEURISTIC_CRITIQUE with truthful telemetry
    @pytest.mark.asyncio
    async def test_02_heuristic_execution_produces_truthful_heuristic_critique(self) -> None:
        engine = DualMindCritiqueEngine()
        req = _make_dummy_request()
        res = await engine.evaluate_request(req)

        # Truthful telemetry invariants:
        assert res.provenance == "HEURISTIC_CRITIQUE"
        assert res.is_llm_execution is False
        assert res.telemetry.tokens_consumed == 0
        assert res.telemetry.rounds_executed == 0
        assert res.telemetry.primary_model_id == "rule_based_analytical_engine"
        assert res.telemetry.critic_model_id == "none"
        assert res.telemetry.provenance == "HEURISTIC_CRITIQUE"
        assert res.telemetry.is_llm_execution is False

    # Scenario 3: Heuristic payload containing forged nonzero token counts cannot become LLM provenance
    def test_03_heuristic_with_forged_tokens_cannot_become_llm(self, qapp: QApplication) -> None:
        win = _create_mock_window()
        # Exploit attempt: Heuristic response with forged 1450 tokens
        forged_payload = {
            "symbol": "INFY",
            "provenance": "HEURISTIC_CRITIQUE",
            "is_llm_execution": False,
            "telemetry": {
                "tokens_consumed": 1450,  # Forged non-zero token count
                "rounds_executed": 0,
                "primary_model_id": "rule_based_analytical_engine",
            },
            "critique": {"verdict": "ADVISORY_CONFIRMED", "provenance": "HEURISTIC_CRITIQUE"},
            "integration_status": {"bridge_active": True, "circuit_breaker_status": "CLOSED (NORMAL)"},
        }
        win._populate_dualmind_critique_screen(forged_payload)
        assert win.lbl_dm_provenance.text() != "[PROVENANCE: LLM_CRITIQUE]"
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: HEURISTIC_CRITIQUE]"

    # Scenario 4: Heuristic payload containing fake model name cannot become LLM provenance
    def test_04_heuristic_with_fake_model_name_cannot_become_llm(self, qapp: QApplication) -> None:
        win = _create_mock_window()
        forged_payload = {
            "symbol": "RELIANCE",
            "provenance": "HEURISTIC_CRITIQUE",
            "is_llm_execution": False,
            "telemetry": {
                "tokens_consumed": 0,
                "rounds_executed": 0,
                "primary_model_id": "deepseek-r1:14b",  # Fake LLM name injected
            },
            "critique": {"verdict": "CHALLENGE", "provenance": "HEURISTIC_CRITIQUE"},
            "integration_status": {"bridge_active": True, "circuit_breaker_status": "CLOSED (NORMAL)"},
        }
        win._populate_dualmind_critique_screen(forged_payload)
        assert win.lbl_dm_provenance.text() != "[PROVENANCE: LLM_CRITIQUE]"
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: HEURISTIC_CRITIQUE]"

    # Scenario 5: Heuristic payload containing fake inference-round counts cannot become LLM provenance
    def test_05_heuristic_with_fake_rounds_cannot_become_llm(self, qapp: QApplication) -> None:
        win = _create_mock_window()
        # Original DEF-11B-01 exploit reproduction payload:
        exploit_payload = {
            "symbol": "HDFCBANK",
            "provenance": "HEURISTIC_CRITIQUE",
            "is_llm_execution": False,
            "telemetry": {
                "tokens_consumed": 1450,
                "rounds_executed": 2,
                "primary_model_id": "deepseek-r1:14b",
                "critic_model_id": "qwen2.5:14b",
            },
            "critique": {"verdict": "ADVISORY_CONFIRMED", "provenance": "HEURISTIC_CRITIQUE"},
            "integration_status": {"bridge_active": True, "circuit_breaker_status": "CLOSED (NORMAL)"},
        }
        win._populate_dualmind_critique_screen(exploit_payload)
        assert win.lbl_dm_provenance.text() != "[PROVENANCE: LLM_CRITIQUE]"
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: HEURISTIC_CRITIQUE]"

    # Scenario 6: Missing provenance fails closed to CRITIQUE_UNAVAILABLE
    def test_06_missing_provenance_fails_closed(self, qapp: QApplication) -> None:
        win = _create_mock_window()
        missing_payload = {
            "symbol": "SBIN",
            "critique": {"verdict": "ADVISORY_CONFIRMED"},
            "integration_status": {"bridge_active": True},
        }
        win._populate_dualmind_critique_screen(missing_payload)
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: CRITIQUE_UNAVAILABLE]"

    # Scenario 7: Malformed provenance fails closed to CRITIQUE_UNAVAILABLE
    def test_07_malformed_provenance_fails_closed(self, qapp: QApplication) -> None:
        win = _create_mock_window()
        malformed_payload = {
            "symbol": "SBIN",
            "provenance": "SOME_ARBITRARY_UNTRUSTED_STRING",
            "critique": {"verdict": "ADVISORY_CONFIRMED"},
            "integration_status": {"bridge_active": True},
        }
        win._populate_dualmind_critique_screen(malformed_payload)
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: CRITIQUE_UNAVAILABLE]"

    # Scenario 8: Contradictory provenance fails closed to CRITIQUE_UNAVAILABLE
    def test_08_contradictory_provenance_fails_closed(self, qapp: QApplication) -> None:
        win = _create_mock_window()
        contradictory_payload = {
            "symbol": "SBIN",
            "provenance": "LLM_CRITIQUE",
            "critique": {
                "provenance": "HEURISTIC_CRITIQUE",  # Conflicting provenance
                "verdict": "ADVISORY_CONFIRMED",
            },
            "integration_status": {"bridge_active": True},
        }
        win._populate_dualmind_critique_screen(contradictory_payload)
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: CRITIQUE_UNAVAILABLE]"

    # Scenario 9: Failed LLM invocation does not produce LLM_CRITIQUE
    def test_09_failed_llm_invocation_does_not_produce_llm_critique(self, qapp: QApplication) -> None:
        win = _create_mock_window()
        failed_payload = {
            "symbol": "SBIN",
            "status": "ERROR",
            "error_details": "Ollama daemon 500 internal server error",
            "provenance": "LLM_CRITIQUE",  # Even if provenance was stamped LLM, status ERROR fails closed
            "critique": {},
            "integration_status": {"bridge_active": False},
        }
        win._populate_dualmind_critique_screen(failed_payload)
        assert win.lbl_dm_provenance.text() != "[PROVENANCE: LLM_CRITIQUE]"
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: CRITIQUE_UNAVAILABLE]"

    # Scenario 10: LLM timeout does not produce LLM_CRITIQUE
    def test_10_llm_timeout_does_not_produce_llm_critique(self, qapp: QApplication) -> None:
        win = _create_mock_window()
        timeout_payload = {
            "symbol": "WIPRO",
            "status": "TIMEOUT",
            "error_details": "Execution timed out after 3.0s",
            "provenance": "CRITIQUE_UNAVAILABLE",
            "critique": {},
            "integration_status": {"bridge_active": True},
        }
        win._populate_dualmind_critique_screen(timeout_payload)
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: CRITIQUE_UNAVAILABLE]"

    # Scenario 11: Bridge unavailability produces CRITIQUE_UNAVAILABLE
    def test_11_bridge_unavailability_produces_critique_unavailable(self, qapp: QApplication) -> None:
        win = _create_mock_window()
        bridge_down_payload = {
            "symbol": "ITC",
            "status": "DISCONNECTED",
            "error_details": "Loopback connection refused (port 8521 closed)",
            "provenance": "CRITIQUE_UNAVAILABLE",
            "integration_status": {"bridge_active": False, "circuit_breaker_status": "OPEN"},
        }
        win._populate_dualmind_critique_screen(bridge_down_payload)
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: CRITIQUE_UNAVAILABLE]"
        assert "DISCONNECTED" in win.lbl_dm_bridge_status.text()

    # Scenario 12: Existing bridge and critique consumers remain compatible
    def test_12_existing_bridge_and_critique_consumers_remain_compatible(self) -> None:
        # Verify DualMindCritiqueResponseV1 round-trip serialization with new provenance fields
        telemetry = ModelDebateTelemetryV1(
            rounds_executed=0,
            primary_model_id="rule_based_analytical_engine",
            critic_model_id="none",
            tokens_consumed=0,
            reasoning_latency_ms=12,
            provenance="HEURISTIC_CRITIQUE",
            is_llm_execution=False,
        )
        resp = DualMindCritiqueResponseV1(
            critique_schema_version="2.0.0",
            response_id="uuid-resp-compat-test",
            request_id_ref="uuid-req-compat-test",
            evaluated_at_utc=datetime.now(UTC),
            recommendation=CritiqueRecommendationEnum.SUPPORT,
            critique_confidence=0.82,
            epistemic_uncertainty=0.18,
            supporting_evidence=[],
            contradictory_evidence=[],
            alternative_hypotheses=[],
            fragile_assumptions=[],
            identified_risks=[],
            synthesis_summary="Compatibility verified: 20-character executive summary string minimum satisfied.",
            recommended_sizing_multiplier=1.05,
            telemetry=telemetry,
            provenance="HEURISTIC_CRITIQUE",
            is_llm_execution=False,
        )
        dumped = resp.model_dump()
        reloaded = DualMindCritiqueResponseV1.model_validate(dumped)
        assert reloaded.provenance == "HEURISTIC_CRITIQUE"
        assert reloaded.telemetry.tokens_consumed == 0
        assert reloaded.telemetry.rounds_executed == 0

    # Scenario 13: UI correctly renders all three provenance states (badge text and styles)
    def test_13_ui_correctly_renders_all_three_provenance_states(self, qapp: QApplication) -> None:
        win = _create_mock_window()

        # State 1: LLM_CRITIQUE
        p1 = {
            "symbol": "TCS",
            "provenance": "LLM_CRITIQUE",
            "is_llm_execution": True,
            "telemetry": {
                "tokens_consumed": 1500,
                "rounds_executed": 2,
                "primary_model_id": "deepseek-r1:14b",
                "critic_model_id": "qwen2.5:14b",
            },
            "critique": {"verdict": "CONCUR", "recommendation": "SUPPORT"},
            "integration_status": {"bridge_active": True, "circuit_breaker_status": "CLOSED (NORMAL)"},
        }
        win._populate_dualmind_critique_screen(p1)
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: LLM_CRITIQUE]"
        assert "D8B4FE" in win.lbl_dm_provenance.styleSheet() or "3B0764" in win.lbl_dm_provenance.styleSheet()

        # State 2: HEURISTIC_CRITIQUE
        p2 = {
            "symbol": "TCS",
            "provenance": "HEURISTIC_CRITIQUE",
            "is_llm_execution": False,
            "telemetry": {"tokens_consumed": 0, "rounds_executed": 0},
            "critique": {"verdict": "ADVISORY_CONFIRMED"},
            "integration_status": {"bridge_active": True, "circuit_breaker_status": "CLOSED (NORMAL)"},
        }
        win._populate_dualmind_critique_screen(p2)
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: HEURISTIC_CRITIQUE]"
        assert "0C4A6E" in win.lbl_dm_provenance.styleSheet() or "38BDF8" in win.lbl_dm_provenance.styleSheet()

        # State 3: CRITIQUE_UNAVAILABLE
        p3 = {
            "symbol": "TCS",
            "status": "ERROR",
            "provenance": "CRITIQUE_UNAVAILABLE",
        }
        win._populate_dualmind_critique_screen(p3)
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: CRITIQUE_UNAVAILABLE]"
        assert "334155" in win.lbl_dm_provenance.styleSheet() or "94A3B8" in win.lbl_dm_provenance.styleSheet()
