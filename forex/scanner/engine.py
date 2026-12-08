"""Forex Market Scanner Service.

Discovers, evaluates, and ranks traded currency pairs across multiple timeframes.
Computes composite conviction scores, pip spreads, volatility metrics, and actionable signals.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

from forex.market_data.cache import ForexCacheManager
from forex.prediction.engine import ForexPredictionEngine
from forex.providers.manager import ForexProviderManager
from forex.registry import ForexPairCategory, ForexRegistry

logger = logging.getLogger("forex.scanner.engine")


class ForexScannerService:
    """Institutional scanner monitoring Forex currency pairs."""

    _instance: ForexScannerService | None = None

    def __init__(self) -> None:
        self._provider_mgr = ForexProviderManager.get_instance()
        self._latest_report: dict[str, Any] = {}
        self._last_scan_time: float = 0.0
        self.watchlist: set[str] = {"EURUSD", "GBPUSD", "USDJPY", "EURJPY", "AUDUSD", "EURGBP", "USDINR"}

    @classmethod
    def get_instance(cls) -> ForexScannerService:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def scan_forex_market(
        self,
        category_filter: str = "ALL",
        signal_filter: str = "ALL",
        min_confidence_pct: int = 0,
        timeframe: str = "5m",
        horizon: str = "1h",
        limit: int = 35,
    ) -> dict[str, Any]:
        """Scans Forex universe and returns ranked opportunity matrix."""
        t0 = time.perf_counter()
        now_dt = datetime.now(UTC)

        all_specs = ForexRegistry.get_all()

        # Apply category filter
        cat_clean = category_filter.strip().upper()
        if cat_clean == "WATCHLIST":
            specs = [s for s in all_specs if s.symbol in self.watchlist]
        elif cat_clean != "ALL":
            specs = [s for s in all_specs if s.category.value == cat_clean]
        else:
            specs = all_specs

        candidates: list[dict[str, Any]] = []

        for spec in specs[:limit]:
            sym = spec.symbol
            # 1. Fetch live top-of-book quote
            quote = self._provider_mgr.fetch_live_quote(sym)
            live_price = quote.mid if quote else 0.0
            spread_pips = quote.spread_pips if quote else spec.typical_spread_pips

            # 2. Fetch candles (from provider or clean cache)
            candles = self._provider_mgr.fetch_candles(sym, timeframe=timeframe, limit=60)
            if not candles:
                candles = ForexCacheManager.load_clean_candles(sym, timeframe=timeframe)

            # 3. Predict & evaluate
            pred = ForexPredictionEngine.evaluate(
                symbol=sym,
                candles=candles,
                current_price=live_price,
                spread_pips=spread_pips,
                timeframe=timeframe,
                horizon=horizon,
            )

            # Signal filtering
            if signal_filter != "ALL" and pred.signal != signal_filter:
                continue
            if pred.confidence_pct < min_confidence_pct:
                continue

            # Composite ranking score: confidence + R:R boost - spread penalty
            is_actionable = pred.signal in ("BUY", "SELL")
            spread_penalty = min(20.0, spread_pips * 4.0)
            score = (
                (pred.confidence_pct * 1.5)
                + (pred.risk_reward_ratio * 10.0 if is_actionable else 0.0)
                - spread_penalty
            )

            # Freshness label
            is_open = ForexRegistry.is_market_open(now_dt)
            if not is_open:
                freshness = "CLOSED (WEEKEND)"
            elif quote and quote.is_live:
                freshness = f"LIVE ({quote.latency_ms:.0f}ms)"
            elif quote:
                freshness = "DELAYED (15M)"
            else:
                freshness = "CACHED"

            price_str = f"{live_price:.{spec.price_precision}f}" if live_price > 0 else "N/A"

            candidates.append({
                "symbol": sym,
                "canonical_symbol": spec.canonical_symbol,
                "display_name": spec.display_name,
                "category": spec.category.value,
                "price": live_price,
                "price_display": price_str,
                "spread_pips": spread_pips,
                "signal": pred.signal,
                "confidence_pct": pred.confidence_pct,
                "p_buy": pred.p_buy,
                "p_neutral": pred.p_neutral,
                "p_sell": pred.p_sell,
                "sl_price": pred.stop_loss_price,
                "sl_pips": pred.stop_loss_pips,
                "tp_price": pred.take_profit_price,
                "tp_pips": pred.take_profit_pips,
                "risk_reward_ratio": pred.risk_reward_ratio,
                "regime": pred.regime,
                "why_summary": pred.why_bullets[0] if pred.why_bullets else "Consolidation",
                "freshness_label": freshness,
                "composite_score": round(score, 1),
            })

        # Rank descending by composite score
        candidates.sort(key=lambda x: x["composite_score"], reverse=True)
        for idx, item in enumerate(candidates, start=1):
            item["rank"] = idx

        scan_dur_ms = (time.perf_counter() - t0) * 1000.0
        self._last_scan_time = time.time()
        self._latest_report = {
            "status": "COMPLETED",
            "timestamp_utc": now_dt.isoformat(),
            "scan_duration_ms": round(scan_dur_ms, 1),
            "category_filter": category_filter,
            "total_pairs_scanned": len(candidates),
            "actionable_opportunities": sum(1 for c in candidates if c["signal"] in ("BUY", "SELL")),
            "rows": candidates,
        }
        return self._latest_report
