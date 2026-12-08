"""Trading Intelligence Platform - Multi-Exchange Market Calendar Engine (Phase 4).

Features:
1. Complete timezone awareness (Asia/Kolkata for NSE/BSE, UTC for Forex and Crypto).
2. Authoritative, versioned, offline holiday schedules for 2024, 2025, 2026, and 2027 (zero network dependency).
3. Session phase detection: PRE_MARKET, REGULAR, POST_MARKET, MUHURAT, and CLOSED.
4. Special Diwali Muhurat trading evening session modeling (market opens in evening on holiday).
5. Forex 24/5 schedule (Sunday 22:00 UTC to Friday 22:00 UTC) with global holiday handling.
6. Crypto 24/7/365 continuous trading schedule.
7. Exchange market halt and circuit breaker management with programmatic offline overrides.
"""

from __future__ import annotations

import threading
from datetime import UTC, date, datetime, time as dtime, timedelta
from typing import ClassVar
from zoneinfo import ZoneInfo

from core.instrument import MarketType
from core.logging import get_logger
from data.canonical_market_data import MarketSessionPhase

logger = get_logger(__name__)

# Timezone Singletons
TZ_IST = ZoneInfo("Asia/Kolkata")
TZ_UTC = ZoneInfo("UTC")


class MultiExchangeMarketCalendar:
    """Institutional multi-exchange trading calendar and session validator."""

    # NSE & BSE Equity Trading Session Hours (Asia/Kolkata)
    PRE_MARKET_START: ClassVar[dtime] = dtime(9, 0, 0)
    PRE_MARKET_END: ClassVar[dtime] = dtime(9, 15, 0)
    REGULAR_START: ClassVar[dtime] = dtime(9, 15, 0)
    REGULAR_END: ClassVar[dtime] = dtime(15, 30, 0)
    POST_MARKET_START: ClassVar[dtime] = dtime(15, 40, 0)
    POST_MARKET_END: ClassVar[dtime] = dtime(16, 0, 0)

    # Versioned Indian Exchange Holidays (2024 - 2027)
    INDIAN_MARKET_HOLIDAYS: ClassVar[dict[int, set[date]]] = {
        2024: {
            date(2024, 1, 22),   # Special Ram Mandir Holiday
            date(2024, 1, 26),   # Republic Day
            date(2024, 3, 8),    # Mahashivratri
            date(2024, 3, 25),   # Holi
            date(2024, 3, 29),   # Good Friday
            date(2024, 4, 11),   # Id-Ul-Fitr
            date(2024, 4, 17),   # Shri Ram Navami
            date(2024, 5, 1),    # Maharashtra Day
            date(2024, 5, 20),   # General Parliamentary Elections (Mumbai)
            date(2024, 6, 17),   # Bakri Id
            date(2024, 7, 17),   # Muharram
            date(2024, 8, 15),   # Independence Day
            date(2024, 10, 2),   # Mahatma Gandhi Jayanti
            date(2024, 11, 1),   # Diwali Laxmi Pujan (Day closed; evening Muhurat open)
            date(2024, 11, 15),  # Guru Nanak Jayanti
            date(2024, 11, 20),  # Maharashtra State Assembly Elections
            date(2024, 12, 25),  # Christmas
        },
        2025: {
            date(2025, 2, 26),   # Mahashivratri
            date(2025, 3, 14),   # Holi
            date(2025, 3, 31),   # Id-Ul-Fitr
            date(2025, 4, 10),   # Mahavir Jayanti
            date(2025, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti
            date(2025, 4, 18),   # Good Friday
            date(2025, 5, 1),    # Maharashtra Day
            date(2025, 6, 7),    # Bakri Id
            date(2025, 8, 15),   # Independence Day
            date(2025, 8, 27),   # Ganesh Chaturthi
            date(2025, 10, 2),   # Mahatma Gandhi Jayanti
            date(2025, 10, 21),  # Diwali Laxmi Pujan (Muhurat session only)
            date(2025, 10, 22),  # Diwali Balipratipada
            date(2025, 11, 5),   # Guru Nanak Jayanti
            date(2025, 12, 25),  # Christmas
        },
        2026: {
            date(2026, 1, 26),   # Republic Day
            date(2026, 2, 16),   # Mahashivratri
            date(2026, 3, 3),    # Holi
            date(2026, 3, 20),   # Id-Ul-Fitr
            date(2026, 4, 3),    # Good Friday
            date(2026, 4, 14),   # Dr. Ambedkar Jayanti
            date(2026, 5, 1),    # Maharashtra Day
            date(2026, 5, 27),   # Bakri Id
            date(2026, 6, 26),   # Muharram
            date(2026, 8, 15),   # Independence Day
            date(2026, 10, 2),   # Mahatma Gandhi Jayanti
            date(2026, 10, 20),  # Dussehra
            date(2026, 11, 8),   # Diwali Laxmi Pujan (Muhurat session only)
            date(2026, 11, 9),   # Diwali Balipratipada
            date(2026, 11, 24),  # Guru Nanak Jayanti
            date(2026, 12, 25),  # Christmas
        },
        2027: {
            date(2027, 1, 26),   # Republic Day
            date(2027, 3, 7),    # Mahashivratri
            date(2027, 3, 22),   # Holi
            date(2027, 3, 26),   # Good Friday
            date(2027, 4, 14),   # Dr. Ambedkar Jayanti
            date(2027, 5, 1),    # Maharashtra Day
            date(2027, 8, 15),   # Independence Day
            date(2027, 10, 2),   # Mahatma Gandhi Jayanti
            date(2027, 10, 29),  # Diwali Laxmi Pujan (Muhurat session only)
            date(2027, 12, 25),  # Christmas
        },
    }

    # Diwali Muhurat Trading Windows (Asia/Kolkata): (date, start_time, end_time)
    MUHURAT_SESSIONS: ClassVar[dict[date, tuple[dtime, dtime]]] = {
        date(2024, 11, 1): (dtime(18, 0, 0), dtime(19, 15, 0)),
        date(2025, 10, 21): (dtime(18, 15, 0), dtime(19, 15, 0)),
        date(2026, 11, 8): (dtime(18, 0, 0), dtime(19, 15, 0)),
        date(2027, 10, 29): (dtime(18, 0, 0), dtime(19, 15, 0)),
    }

    # Global FX Fixed Holidays (Dec 25 and Jan 1)
    FOREX_GLOBAL_HOLIDAYS: ClassVar[set[tuple[int, int]]] = {
        (12, 25),  # Christmas
        (1, 1),    # New Year's Day
    }

    _lock: ClassVar[threading.RLock] = threading.RLock()
    _market_halts: ClassVar[dict[MarketType, datetime]] = {}  # MarketType -> Halts until UTC
    _custom_holiday_overrides: ClassVar[set[date]] = set()

    @classmethod
    def register_market_halt(cls, market: MarketType, resume_at_utc: datetime) -> None:
        """Register temporary market halt (e.g. index circuit breaker trip)."""
        with cls._lock:
            cls._market_halts[market] = resume_at_utc
            logger.warning("Market halt registered", market=market.value, resume_at=resume_at_utc.isoformat())

    @classmethod
    def clear_market_halt(cls, market: MarketType) -> None:
        with cls._lock:
            cls._market_halts.pop(market, None)

    @classmethod
    def add_holiday_override(cls, holiday: date) -> None:
        """Register custom offline holiday override."""
        with cls._lock:
            cls._custom_holiday_overrides.add(holiday)

    @classmethod
    def is_market_halted(cls, market: MarketType, dt_utc: datetime | None = None) -> bool:
        """Check if market is currently subject to an active trading halt."""
        now = dt_utc or datetime.now(UTC)
        with cls._lock:
            resume_time = cls._market_halts.get(market)
            if resume_time and now < resume_time:
                return True
            if resume_time and now >= resume_time:
                cls._market_halts.pop(market, None)
            return False

    @classmethod
    def is_indian_holiday(cls, check_date: date) -> bool:
        """Check if date is a declared NSE/BSE holiday."""
        with cls._lock:
            if check_date in cls._custom_holiday_overrides:
                return True
        year_holidays = cls.INDIAN_MARKET_HOLIDAYS.get(check_date.year, set())
        return check_date in year_holidays

    @classmethod
    def get_session_phase(cls, market: MarketType, dt: datetime | None = None) -> MarketSessionPhase:
        """Authoritatively evaluate the exact market session phase for a given timestamp."""
        now_utc = dt.astimezone(UTC) if dt else datetime.now(UTC)

        # Check circuit halts
        if cls.is_market_halted(market, now_utc):
            return MarketSessionPhase.CLOSED

        # 1. Crypto: 24/7 Continuous
        if market == MarketType.CRYPTO:
            return MarketSessionPhase.REGULAR

        # 2. Quotex: Strictly quarantined platform, always reported CLOSED/UNAVAILABLE
        if market == MarketType.QUOTEX:
            return MarketSessionPhase.CLOSED

        # 3. Forex: 24/5 Schedule (Sunday 22:00 UTC to Friday 22:00 UTC)
        if market == MarketType.FOREX:
            # Check global holidays (Christmas & New Year)
            if (now_utc.month, now_utc.day) in cls.FOREX_GLOBAL_HOLIDAYS:
                return MarketSessionPhase.CLOSED

            weekday = now_utc.weekday()  # Monday=0, Sunday=6
            hour = now_utc.hour
            minute = now_utc.minute

            # Weekend closure: Friday 22:00 UTC to Sunday 22:00 UTC
            if weekday == 4 and (hour > 22 or (hour == 22 and minute > 0)):  # Friday post 22:00 UTC
                return MarketSessionPhase.CLOSED
            if weekday == 5:  # Saturday full day
                return MarketSessionPhase.CLOSED
            if weekday == 6 and (hour < 22):  # Sunday pre 22:00 UTC
                return MarketSessionPhase.CLOSED

            return MarketSessionPhase.REGULAR

        # 4. Indian Equities (NSE / BSE)
        if market in (MarketType.NSE, MarketType.BSE):
            dt_ist = now_utc.astimezone(TZ_IST)
            current_date = dt_ist.date()
            current_time = dt_ist.time()

            # Check special Diwali Muhurat session first
            muhurat = cls.MUHURAT_SESSIONS.get(current_date)
            if muhurat:
                m_start, m_end = muhurat
                if m_start <= current_time <= m_end:
                    return MarketSessionPhase.MUHURAT

            # Standard weekend check (Saturday=5, Sunday=6)
            if dt_ist.weekday() in (5, 6):
                return MarketSessionPhase.CLOSED

            # Standard holiday check
            if cls.is_indian_holiday(current_date):
                return MarketSessionPhase.CLOSED

            # Weekday Trading Hours (IST)
            if cls.PRE_MARKET_START <= current_time < cls.PRE_MARKET_END:
                return MarketSessionPhase.PRE_MARKET
            if cls.REGULAR_START <= current_time <= cls.REGULAR_END:
                return MarketSessionPhase.REGULAR
            if cls.POST_MARKET_START <= current_time <= cls.POST_MARKET_END:
                return MarketSessionPhase.POST_MARKET

            return MarketSessionPhase.CLOSED

        return MarketSessionPhase.UNKNOWN

    @classmethod
    def is_market_open(cls, market: MarketType, dt: datetime | None = None) -> bool:
        """Return True if market is currently active for trading (REGULAR or MUHURAT)."""
        phase = cls.get_session_phase(market, dt)
        return phase in (MarketSessionPhase.REGULAR, MarketSessionPhase.MUHURAT)

    @classmethod
    def get_next_open(cls, market: MarketType, from_dt: datetime | None = None) -> datetime:
        """Find next regular market open timestamp (UTC) by stepping forward in time."""
        current = from_dt.astimezone(UTC) if from_dt else datetime.now(UTC)

        if market == MarketType.CRYPTO:
            return current

        if market == MarketType.FOREX:
            # Step in 15-minute increments up to 7 days
            step = timedelta(minutes=15)
            for _ in range(7 * 24 * 4):
                current += step
                if cls.is_market_open(market, current):
                    return current
            return current

        if market in (MarketType.NSE, MarketType.BSE):
            ist_dt = current.astimezone(TZ_IST)
            # Scan next 14 days
            for day_offset in range(14):
                candidate_date = ist_dt.date() + timedelta(days=day_offset)

                # Check Muhurat
                if candidate_date in cls.MUHURAT_SESSIONS:
                    m_start, _ = cls.MUHURAT_SESSIONS[candidate_date]
                    m_open = datetime.combine(candidate_date, m_start, tzinfo=TZ_IST).astimezone(UTC)
                    if m_open > current:
                        return m_open

                # Skip weekend or holiday
                if candidate_date.weekday() in (5, 6) or cls.is_indian_holiday(candidate_date):
                    continue

                reg_open = datetime.combine(candidate_date, cls.REGULAR_START, tzinfo=TZ_IST).astimezone(UTC)
                if reg_open > current:
                    return reg_open

        return current
