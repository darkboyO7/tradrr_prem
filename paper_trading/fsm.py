"""Trading Intelligence Platform - Autonomous Trading Finite State Machine (FSM).

Implements the institutional 9-state governance FSM for autonomous paper trading:
1. STOPPED: Subsystems idle, no trading loops running.
2. RECOVERY: Replaying ledger, restoring baseline equity, and reconstructing open positions.
3. OBSERVATION: Market feeds live, ML models predicting, scanner running; execution suppressed.
4. MARKET_CLOSED: Outside exchange trading hours (e.g. NSE 09:15-15:30 IST); execution suspended.
5. PAPER_TRADING: Active autonomous simulated trading with pre-trade RiskEngine approval.
6. PAUSED: Operator temporarily suspended autonomous order execution.
7. DATA_UNAVAILABLE: Market data feed disconnected, stale (>60s), or quarantined.
8. RISK_LOCKOUT: Risk limits breached (daily loss >= 2%, peak DD >= 10%, 5 consecutive losses).
9. EMERGENCY_STOP: Operator kill switch engaged; fail-closed liquidation and immediate order cancellation.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, date, datetime, time, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

_IST_TZ = ZoneInfo("Asia/Kolkata")
_NY_TZ = ZoneInfo("America/New_York")
_FIXED_NSE_HOLIDAY_MONTH_DAY: set[tuple[int, int]] = {
    (1, 26),   # Republic Day
    (5, 1),    # Maharashtra Day
    (8, 15),   # Independence Day
    (10, 2),   # Gandhi Jayanti
    (12, 25),  # Christmas Day
}

from core.config import settings
from core.logging import get_logger
from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    resolve_paper_file,
)
from paper_trading.engine import PaperTradingEngine
from risk.engine import RiskEngine

logger = get_logger(__name__)

DEFAULT_FSM_STATE_PATH = Path("data/paper_trading/fsm_state.json")
_PROD_FSM_STATE_PATH = PROD_DATA_DIR / "paper_trading" / "fsm_state.json"


class AutonomousState(str, Enum):
    """Institutional 9-state lifecycle for autonomous paper trading."""

    STOPPED = "STOPPED"
    RECOVERY = "RECOVERY"
    OBSERVATION = "OBSERVATION"
    MARKET_CLOSED = "MARKET_CLOSED"
    PAPER_TRADING = "PAPER_TRADING"
    PAUSED = "PAUSED"
    DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
    RISK_LOCKOUT = "RISK_LOCKOUT"
    EMERGENCY_STOP = "EMERGENCY_STOP"


VALID_TRANSITIONS: dict[AutonomousState, set[AutonomousState]] = {
    AutonomousState.STOPPED: {
        AutonomousState.RECOVERY,
        AutonomousState.EMERGENCY_STOP,
    },
    AutonomousState.RECOVERY: {
        AutonomousState.OBSERVATION,
        AutonomousState.STOPPED,
        AutonomousState.EMERGENCY_STOP,
    },
    AutonomousState.OBSERVATION: {
        AutonomousState.PAPER_TRADING,
        AutonomousState.MARKET_CLOSED,
        AutonomousState.DATA_UNAVAILABLE,
        AutonomousState.PAUSED,
        AutonomousState.STOPPED,
        AutonomousState.EMERGENCY_STOP,
    },
    AutonomousState.PAPER_TRADING: {
        AutonomousState.PAUSED,
        AutonomousState.MARKET_CLOSED,
        AutonomousState.DATA_UNAVAILABLE,
        AutonomousState.RISK_LOCKOUT,
        AutonomousState.OBSERVATION,
        AutonomousState.STOPPED,
        AutonomousState.EMERGENCY_STOP,
    },
    AutonomousState.PAUSED: {
        AutonomousState.PAPER_TRADING,
        AutonomousState.OBSERVATION,
        AutonomousState.STOPPED,
        AutonomousState.EMERGENCY_STOP,
    },
    AutonomousState.MARKET_CLOSED: {
        AutonomousState.OBSERVATION,
        AutonomousState.PAPER_TRADING,
        AutonomousState.STOPPED,
        AutonomousState.EMERGENCY_STOP,
    },
    AutonomousState.DATA_UNAVAILABLE: {
        AutonomousState.PAPER_TRADING,
        AutonomousState.OBSERVATION,
        AutonomousState.STOPPED,
        AutonomousState.EMERGENCY_STOP,
    },
    AutonomousState.RISK_LOCKOUT: {
        AutonomousState.OBSERVATION,
        AutonomousState.STOPPED,
        AutonomousState.EMERGENCY_STOP,
    },
    AutonomousState.EMERGENCY_STOP: {
        AutonomousState.STOPPED,
    },
}


class AutonomousTradingFSM:
    """State machine governing autonomous paper execution lifecycle and safety interlocks."""

    _instance: AutonomousTradingFSM | None = None
    _singleton_lock = threading.Lock()

    def __init__(
        self,
        engine: PaperTradingEngine | None = None,
        risk_engine: RiskEngine | None = None,
        persistence_path: Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.engine = engine or PaperTradingEngine.get_instance()
        self.risk_engine = risk_engine or RiskEngine.get_instance()
        self.persistence_path = resolve_paper_file(
            "fsm_state.json",
            persistence_path,
            current_module_path=DEFAULT_FSM_STATE_PATH,
        )

        self._state: AutonomousState = AutonomousState.STOPPED
        self._state_reason: str = "System initialized in STOPPED state."
        self._last_state_change: datetime = datetime.now(UTC)
        self._operator_authorized: bool = False
        self._listeners: list[Callable[[AutonomousState, str], None]] = []

        self._load_persisted_state()

    @classmethod
    def get_instance(cls, engine: PaperTradingEngine | None = None, risk_engine: RiskEngine | None = None) -> AutonomousTradingFSM:
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls(engine=engine, risk_engine=risk_engine)
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._singleton_lock:
            cls._instance = None

    @property
    def current_state(self) -> AutonomousState:
        with self._lock:
            return self._state

    @property
    def state(self) -> AutonomousState:
        return self.current_state

    @property
    def operator_authorized(self) -> bool:
        with self._lock:
            return self._operator_authorized

    @property
    def state_reason(self) -> str:
        with self._lock:
            return self._state_reason

    @property
    def is_autonomous_active(self) -> bool:
        with self._lock:
            return self._state == AutonomousState.PAPER_TRADING

    def is_trading_allowed(self) -> bool:
        """Returns True if simulated order execution is allowed (active in PAPER_TRADING)."""
        with self._lock:
            return self._state == AutonomousState.PAPER_TRADING

    def add_state_listener(self, listener: Callable[[AutonomousState, str], None]) -> None:
        with self._lock:
            self._listeners.append(listener)

    def transition_to(
        self,
        target_state: AutonomousState | str,
        reason: str = "",
        operator_authorized: bool = False,
    ) -> bool:
        """Attempt to transition to target state enforcing transition matrix and authority rules."""
        with self._lock:
            if isinstance(target_state, str):
                try:
                    target_state = AutonomousState(target_state.upper())
                except ValueError:
                    logger.error("Invalid target state name: %s", target_state)
                    return False

            if target_state == self._state:
                return True

            # Emergency Stop is always allowed from any state
            if target_state != AutonomousState.EMERGENCY_STOP:
                allowed_next = VALID_TRANSITIONS.get(self._state, set())
                if target_state not in allowed_next:
                    logger.warning(
                        "Illegal FSM state transition rejected: %s -> %s",
                        self._state.value,
                        target_state.value,
                    )
                    return False

            # Gating entry into active PAPER_TRADING
            if target_state == AutonomousState.PAPER_TRADING:
                is_auth = operator_authorized or self._operator_authorized or getattr(settings, "ENABLE_AUTONOMOUS_PAPER_TRADING", False)
                if not is_auth:
                    logger.warning(
                        "Autonomous paper trading transition rejected: Operator authorization required."
                    )
                    return False
                self._operator_authorized = True

            prev_state = self._state
            self._state = target_state
            self._state_reason = reason or f"Transitioned from {prev_state.value} to {target_state.value}."
            self._last_state_change = datetime.now(UTC)

            logger.info(
                "FSM State Transition: %s -> %s | Reason: %s",
                prev_state.value,
                target_state.value,
                self._state_reason,
            )

            self._persist_state()

            # Notify observers
            for listener in list(self._listeners):
                try:
                    listener(self._state, self._state_reason)
                except Exception as exc:
                    logger.error("Error in FSM listener: %s", exc)

            return True

    def start_system(self) -> bool:
        """Bootstrap system: STOPPED -> RECOVERY -> OBSERVATION."""
        with self._lock:
            if self._state not in (AutonomousState.STOPPED, AutonomousState.EMERGENCY_STOP):
                return False

            # Step 1: RECOVERY
            if not self.transition_to(AutonomousState.RECOVERY, reason="System boot: Replaying ledger."):
                return False

            try:
                self.engine.recover_state_from_ledger()
            except Exception as exc:
                logger.error("Ledger recovery failed: %s", exc)
                self.transition_to(AutonomousState.STOPPED, reason=f"Ledger recovery failure: {exc}")
                return False

            # Step 2: OBSERVATION
            return self.transition_to(
                AutonomousState.OBSERVATION,
                reason="Recovery complete. Ingesting feeds and generating predictions.",
            )

    def authorize_autonomous_trading(self) -> bool:
        """Operator explicitly authorizes active autonomous simulated order execution."""
        with self._lock:
            self._operator_authorized = True
            if self._state == AutonomousState.OBSERVATION:
                return self.transition_to(
                    AutonomousState.PAPER_TRADING,
                    reason="Operator enabled autonomous paper trading.",
                    operator_authorized=True,
                )
            return True

    def revoke_autonomous_trading(self) -> bool:
        """Operator revokes active autonomous execution authority."""
        with self._lock:
            self._operator_authorized = False
            if self._state == AutonomousState.PAPER_TRADING:
                return self.transition_to(
                    AutonomousState.OBSERVATION,
                    reason="Operator disabled autonomous paper trading (observation mode active).",
                )
            return True

    def pause(self, reason: str = "Operator paused trading.") -> bool:
        """Pause active paper trading."""
        with self._lock:
            if self._state == AutonomousState.PAPER_TRADING:
                return self.transition_to(AutonomousState.PAUSED, reason=reason)
            return False

    def resume(self, reason: str = "Operator resumed trading.") -> bool:
        """Resume trading from PAUSED state."""
        with self._lock:
            if self._state == AutonomousState.PAUSED:
                return self.transition_to(
                    AutonomousState.PAPER_TRADING,
                    reason=reason,
                    operator_authorized=self._operator_authorized,
                )
            return False

    def emergency_stop(self, reason: str = "OPERATOR_KILL_SWITCH_ACTIVATED") -> bool:
        """Emergency Kill Switch: Liquidate all open positions, cancel orders, and halt."""
        with self._lock:
            logger.critical("EMERGENCY KILL SWITCH TRIGGERED: %s", reason)
            self.transition_to(AutonomousState.EMERGENCY_STOP, reason=reason)

            # Cancel all pending orders
            cancelled = self.engine.cancel_all_orders()
            # Fail-closed liquidation: close all open positions at market
            closed = self.engine.close_all_positions(reason=f"EMERGENCY_STOP: {reason}")

            logger.critical(
                "Emergency liquidation complete: %d orders cancelled, %d positions liquidated.",
                cancelled,
                closed,
            )
            # Remain locked in EMERGENCY_STOP until explicit operator override reset
            self._operator_authorized = False
            return True

    def evaluate_market_hours(
        self,
        now_time: time | None = None,
        market: str = "NSE",
        now_dt: datetime | None = None,
    ) -> None:
        """Auto-transition between PAPER_TRADING and MARKET_CLOSED based on exchange calendar & hours."""
        with self._lock:
            mkt = str(market or "NSE").upper().strip()
            ref_utc = (
                now_dt.astimezone(UTC)
                if (now_dt is not None and now_dt.tzinfo is not None)
                else (now_dt.replace(tzinfo=UTC) if now_dt is not None else datetime.now(UTC))
            )

            if mkt in ("FOREX", "FX"):
                ny_dt = ref_utc.astimezone(_NY_TZ)
                if now_time is not None and now_dt is None:
                    ny_dt = datetime.combine(ny_dt.date(), now_time, tzinfo=_NY_TZ)
                wd = ny_dt.weekday()
                ny_t = ny_dt.time()
                # Interbank FX runs continuously Sunday 17:00 America/New_York through Friday 17:00 America/New_York
                is_open = (
                    (wd in (0, 1, 2, 3))
                    or (wd == 6 and ny_t >= time(17, 0))
                    or (wd == 4 and ny_t < time(17, 0))
                )
                reason_closed = f"Outside FX 24/5 session ({ny_dt.strftime('%a %H:%M:%S')} NY)."
            elif mkt == "CRYPTO":
                is_open = True
                reason_closed = ""
            else:
                ist_dt = ref_utc.astimezone(_IST_TZ)
                if now_time is not None and now_dt is None:
                    ist_dt = datetime.combine(ist_dt.date(), now_time, tzinfo=_IST_TZ)
                t = ist_dt.time()
                is_weekday = ist_dt.weekday() < 5
                is_holiday = (ist_dt.month, ist_dt.day) in _FIXED_NSE_HOLIDAY_MONTH_DAY
                is_open = is_weekday and not is_holiday and (time(9, 15) <= t <= time(15, 30))
                if not is_weekday or is_holiday:
                    reason_closed = f"Exchange closed (weekend/holiday on {ist_dt.strftime('%Y-%m-%d %a')} IST)."
                else:
                    reason_closed = f"Outside trading hours ({t.strftime('%H:%M:%S')} IST)."

            if not is_open:
                if self._state == AutonomousState.PAPER_TRADING:
                    self.transition_to(
                        AutonomousState.MARKET_CLOSED,
                        reason=reason_closed,
                    )
            else:
                if self._state == AutonomousState.MARKET_CLOSED:
                    if self._operator_authorized:
                        self.transition_to(
                            AutonomousState.PAPER_TRADING,
                            reason="Market opened. Resuming autonomous paper trading.",
                            operator_authorized=True,
                        )
                    else:
                        self.transition_to(
                            AutonomousState.OBSERVATION,
                            reason="Market opened. Entering observation mode.",
                        )

    def evaluate_data_health(self, is_feed_healthy: bool, staleness_seconds: float = 0.0) -> None:
        """Auto-transition between PAPER_TRADING and DATA_UNAVAILABLE."""
        with self._lock:
            if not is_feed_healthy or staleness_seconds > 60.0:
                if self._state == AutonomousState.PAPER_TRADING:
                    self.transition_to(
                        AutonomousState.DATA_UNAVAILABLE,
                        reason=f"Market data feed unhealthy/stale ({staleness_seconds:.1f}s lag).",
                    )
            else:
                if self._state == AutonomousState.DATA_UNAVAILABLE:
                    if self._operator_authorized:
                        self.transition_to(
                            AutonomousState.PAPER_TRADING,
                            reason="Market data health restored.",
                            operator_authorized=True,
                        )
                    else:
                        self.transition_to(
                            AutonomousState.OBSERVATION,
                            reason="Market data health restored in observation mode.",
                        )

    def evaluate_risk_circuit_breakers(self) -> None:
        """Auto-transition to RISK_LOCKOUT if any risk limit is tripped."""
        with self._lock:
            # Check Daily Loss
            if self.engine.is_daily_loss_limit_breached:
                if self._state == AutonomousState.PAPER_TRADING:
                    self.transition_to(
                        AutonomousState.RISK_LOCKOUT,
                        reason="Daily loss circuit breaker tripped (>= 2.0%).",
                    )
                return

            # Check Peak Drawdown
            if self.engine.is_peak_drawdown_limit_breached:
                if self._state == AutonomousState.PAPER_TRADING:
                    self.transition_to(
                        AutonomousState.RISK_LOCKOUT,
                        reason="Peak drawdown circuit breaker tripped (>= 10.0%).",
                    )
                return

            # Check Consecutive Losses Lockout
            if getattr(self.risk_engine, "session_lockout", False):
                if self._state == AutonomousState.PAPER_TRADING:
                    self.transition_to(
                        AutonomousState.RISK_LOCKOUT,
                        reason="Risk Engine: 5 consecutive losses session lockout.",
                    )
                return

    def unlock_risk_lockout(self, manual_operator_override: bool = False) -> bool:
        """Unlock from RISK_LOCKOUT back to OBSERVATION."""
        with self._lock:
            if self._state != AutonomousState.RISK_LOCKOUT:
                return False

            # If daily loss rolled over or manual override provided
            can_unlock = manual_operator_override or (
                not self.engine.is_daily_loss_limit_breached
                and not self.engine.is_peak_drawdown_limit_breached
                and not getattr(self.risk_engine, "session_lockout", False)
            )

            if can_unlock:
                if manual_operator_override:
                    self.engine.lockout_state = "NORMAL"
                    self.engine.lockout_reason = None
                    self.risk_engine.reset_daily_session()

                return self.transition_to(
                    AutonomousState.OBSERVATION,
                    reason="Risk lockout resolved. Observation mode restored.",
                )

            logger.warning("Risk lockout unlock rejected: Circuit breakers remain breached.")
            return False

    def operator_override_reset(self) -> bool:
        """Operator manual reset from EMERGENCY_STOP back to STOPPED."""
        with self._lock:
            if self._state == AutonomousState.EMERGENCY_STOP:
                return self.transition_to(
                    AutonomousState.STOPPED,
                    reason="Operator manual override reset.",
                    operator_authorized=False,
                )
            return False

    def to_dict(self) -> dict[str, Any]:
        """Convert FSM state to dictionary representation."""
        with self._lock:
            return {
                "state": self._state.value,
                "reason": self._state_reason,
                "operator_authorized": self._operator_authorized,
                "is_trading_allowed": self.is_trading_allowed(),
                "is_autonomous_active": self.is_autonomous_active,
                "last_change": self._last_state_change.isoformat(),
            }

    def _persist_state(self) -> None:
        """Persist FSM state to disk."""
        assert_isolated_storage_write(self.persistence_path)
        try:
            self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "state": self._state.value,
                "reason": self._state_reason,
                "last_change": self._last_state_change.isoformat(),
                "operator_authorized": self._operator_authorized,
            }
            tmp_path = self.persistence_path.with_suffix(".tmp")
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            tmp_path.replace(self.persistence_path)
        except PermissionError:
            raise
        except Exception as exc:
            logger.error("Failed to persist FSM state: %s", exc)

    def _load_persisted_state(self) -> None:
        """Load persisted state if available."""
        if not self.persistence_path.exists():
            return
        try:
            with open(self.persistence_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            saved_state_str = data.get("state", "STOPPED")
            self._state = AutonomousState(saved_state_str)
            self._state_reason = data.get("reason", "Restored from persistent state.")
            self._operator_authorized = data.get("operator_authorized", False)
            ts_str = data.get("last_change")
            if ts_str:
                self._last_state_change = datetime.fromisoformat(ts_str)
        except Exception as exc:
            logger.warning("Could not restore persisted FSM state, starting STOPPED: %s", exc)
            self._state = AutonomousState.STOPPED
