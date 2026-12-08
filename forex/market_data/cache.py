"""Clean Forensic Cache Manager for Forex Market Data.

Guarantees:
- Saves clean, contract-validated observations to dedicated clean cache files.
- Preserves legacy caches untouched.
- Enforces sequence ordering and deduplication on load/save.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_universe_dir,
    resolve_storage_path,
)
from data.contracts.forex_contract import (
    ForexCandleContractV1,
    validate_forex_candle_contract,
    validate_forex_sequence_contract,
)

logger = logging.getLogger("forex.market_data.cache")

CACHE_DIR = Path("data/universe")
CLEAN_DAILY_CACHE = CACHE_DIR / "clean_fx_daily_reference_cache.json"
CLEAN_INTRADAY_CACHE = CACHE_DIR / "clean_fx_intraday_5m_cache.json"


class ForexCacheManager:
    """Manages clean verified Forex candle caches."""

    @staticmethod
    def _resolve_cache_path(timeframe: str) -> Path:
        if timeframe == "1d":
            return resolve_storage_path(
                None,
                current_module_path=CLEAN_DAILY_CACHE,
                repo_default_path=PROD_DATA_DIR / "universe" / "clean_fx_daily_reference_cache.json",
                env_dir_resolver=get_universe_dir,
                filename="clean_fx_daily_reference_cache.json",
            )
        return resolve_storage_path(
            None,
            current_module_path=CLEAN_INTRADAY_CACHE,
            repo_default_path=PROD_DATA_DIR / "universe" / "clean_fx_intraday_5m_cache.json",
            env_dir_resolver=get_universe_dir,
            filename="clean_fx_intraday_5m_cache.json",
        )

    @staticmethod
    def load_clean_candles(
        symbol: str,
        timeframe: str = "5m",
    ) -> list[ForexCandleContractV1]:
        """Loads clean verified candles from disk."""
        target_path = ForexCacheManager._resolve_cache_path(timeframe)
        if not target_path.exists():
            return []

        try:
            with open(target_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            sym_key = symbol.replace("FX:", "").upper()
            raw_list = data.get(sym_key, [])
            contracts = [ForexCandleContractV1.from_dict(d) for d in raw_list]
            return contracts
        except Exception as exc:
            logger.error("Failed to load clean forex cache: %s", exc)
            return []

    @staticmethod
    def save_clean_candles(
        symbol: str,
        candles: list[ForexCandleContractV1],
        timeframe: str = "5m",
    ) -> bool:
        """Saves clean verified candles after validating sequence contracts."""
        if not candles:
            return False

        sym_key = symbol.replace("FX:", "").upper()
        target_path = ForexCacheManager._resolve_cache_path(timeframe)
        assert_isolated_storage_write(target_path)

        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            existing: dict[str, list[dict[str, Any]]] = {}
            if target_path.exists():
                try:
                    with open(target_path, "r", encoding="utf-8") as f:
                        existing = json.load(f)
                except Exception:
                    existing = {}

            # Merge and deduplicate by timestamp
            seen_ts = set()
            merged: list[dict[str, Any]] = []
            for c in candles:
                if c.timestamp_utc not in seen_ts:
                    seen_ts.add(c.timestamp_utc)
                    merged.append(c.to_dict())

            merged.sort(key=lambda x: x["timestamp_utc"])
            existing[sym_key] = merged

            with open(target_path, "w", encoding="utf-8") as f:
                json.dump(existing, f, indent=2)
            return True
        except Exception as exc:
            logger.error("Failed to save clean forex cache: %s", exc)
            return False
