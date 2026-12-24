"""Trading Intelligence Platform - Core Configuration Engine.

Handles environment-driven settings, path resolution, validation,
and default application configurations.
"""

import math
from pathlib import Path
import sys
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_NAME = "JARVIS — Trading Intelligence Platform"
APP_VERSION = "2.1.0"


def _default_base_dir() -> Path:
    """Resolve application base directory safely in source and PyInstaller frozen modes."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Global system configuration settings with environment variable overrides."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Base Paths
    BASE_DIR: Path = Field(default_factory=_default_base_dir)
    APP_NAME: str = APP_NAME
    APP_VERSION: str = APP_VERSION

    # Application Environment
    ENVIRONMENT: Literal["development", "staging", "production", "test"] = "development"
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    LOG_JSON: bool = False
    APP_HOST: str = "127.0.0.1"  # Default to loopback for security isolation
    APP_PORT: int = 8000

    # API Security & Isolation
    API_KEY: str = ""
    REQUIRE_API_KEY: bool = False
    DEFAULT_TENANT_ID: str = "default_tenant"
    ENFORCE_LOOPBACK_BINDING: bool = True

    # Local Read-Only Bridge (DualMind Integration Phase 1 - Disabled by default)
    ENABLE_LOCAL_BRIDGE: bool = False
    BRIDGE_HOST: str = "127.0.0.1"
    BRIDGE_PORT: int = 8765
    BRIDGE_REQUIRE_AUTH: bool = True
    BRIDGE_REQUEST_TIMEOUT_SECONDS: float = 8.0
    BRIDGE_MAX_RESPONSE_BYTES: int = 1_048_576
    BRIDGE_RATE_LIMIT_RPM: int = 60
    BRIDGE_ALLOWED_HOSTS: list[str] | str = ["127.0.0.1", "localhost", "[::1]"]
    BRIDGE_REGISTRY_PATH: Path = Field(
        default_factory=lambda: _default_base_dir() / "data" / "bridge" / "token_registry.json"
    )

    # TimescaleDB / PostgreSQL
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "trading_db"
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres_password_dev"
    POSTGRES_POOL_SIZE: int = 10
    POSTGRES_MAX_OVERFLOW: int = 20
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres_password_dev@localhost:5432/trading_db"

    # SQLite fallback for standalone local development / unit tests
    SQLITE_DATABASE_PATH: Path = Field(
        default_factory=lambda: _default_base_dir() / "data" / "trading.db"
    )
    MODEL_STORAGE_DIR: Path = Field(
        default_factory=lambda: _default_base_dir() / "models_store"
    )
    HISTORICAL_DATA_DIR: Path = Field(
        default_factory=lambda: _default_base_dir() / "data" / "historical_candles"
    )

    # Redis Cache & Bus
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: str = ""
    USE_IN_MEMORY_CACHE_FALLBACK: bool = True

    # MLflow Tracking
    MLFLOW_TRACKING_URI: str = "http://localhost:5000"
    MLFLOW_ARTIFACT_ROOT: str = "./mlartifacts"

    # Market Data Ingestion
    DEFAULT_DATA_PROVIDER: str = "coinbase_ws"
    ENABLE_LIVE_MARKET_DATA_FETCH: bool = True
    ENABLE_LIVE_INGESTION: bool = False
    ENABLE_BACKGROUND_OUTCOME_RESOLVER: bool = False
    ENABLE_LEARNING_CYCLE: bool = False
    ENABLE_SIMULATED_EXECUTION: bool = True

    # Neural Intelligence Shadow Mode (Disabled by default; strictly analytical, zero trade authority)
    ENABLE_NEURAL_SHADOW: bool = False
    NEURAL_SHADOW_REGISTRY_DIR: str = ""
    NEURAL_SHADOW_OUTPUT_DIR: str = ""
    NEURAL_SHADOW_TIMEOUT_MS: float = 250.0
    ENABLE_AUTONOMOUS_PAPER_TRADING: bool = False
    ENFORCE_RISK_TOKENS: bool = True
    RISK_TOKEN_SECRET_KEY: str = Field(default="", repr=False)
    RISK_TOKEN_SECRET_FILE: Path = Field(
        default_factory=lambda: _default_base_dir() / "data" / "security" / "risk_token.key"
    )
    RISK_TOKEN_KEY_VERSION: str = "v1"
    RISK_TOKEN_TTL_SECONDS: float = 30.0
    RISK_TOKEN_REPLAY_DB_PATH: Path = Field(
        default_factory=lambda: _default_base_dir() / "data" / "paper_trading" / "token_replay.db"
    )
    ENABLE_LIVE_TRADING: bool = False
    ENABLE_MODEL_AUTO_PROMOTION: bool = False
    ENABLE_SNAPSHOT_RESTORE: bool = False

    # Autonomous Continuous Learning & Governance Configuration
    ENABLE_CONTINUOUS_LEARNING_PIPELINE: bool = True
    LEARNING_MIN_SAMPLES_TO_TRAIN: int = 20
    LEARNING_TRAIN_RATIO: float = 0.70
    LEARNING_MIN_OOS_SAMPLES: int = 15
    LEARNING_SHADOW_MODE_ONLY: bool = True
    LEARNING_DRIFT_PSI_THRESHOLD: float = 0.20
    LEARNING_DRIFT_KS_PVALUE_THRESHOLD: float = 0.05
    LEARNING_WORKER_POLL_INTERVAL_SECS: float = 30.0
    LEARNING_DATASET_DIR: str = "data/learning/datasets"
    LEARNING_CANDIDATES_DIR: str = "models/candidates"
    LEARNING_REPORTS_DIR: str = "data/learning/reports"
    LEARNING_AUDIT_LEDGER_PATH: str = "data/learning/learning_audit_ledger.jsonl"
    LEARNING_STATE_PATH: str = "data/learning/learning_controller_state.json"
    LEARNING_RESOLVED_OUTCOMES_PATH: str = "data/learning/resolved_learning_outcomes.jsonl"

    # Controlled Paper Trading Configuration
    PAPER_STARTING_CAPITAL: float = 100000.0
    PAPER_RISK_PER_TRADE_PCT: float = 0.01
    PAPER_MAX_RISK_PER_TRADE_INR: float = 1000.0
    PAPER_MAX_OPEN_POSITIONS: int = 5
    PAPER_MAX_PORTFOLIO_RISK_PCT: float = 0.02
    PAPER_MAX_DAILY_LOSS_PCT: float = 0.02
    PAPER_HALF_SPREAD_BPS: float = 1.0
    PAPER_SLIPPAGE_BPS: float = 1.5
    PAPER_TAKER_FEE_PCT: float = 0.0006
    PAPER_MAKER_FEE_PCT: float = 0.0002
    PAPER_MIN_RISK_REWARD_RATIO: float = 1.2
    DEFAULT_SYMBOLS: list[str] | str = ["BTC-USD", "ETH-USD", "SOL-USD"]
    STALE_DATA_THRESHOLD_SECONDS: float = 15.0
    WS_RECONNECT_INITIAL_DELAY_SECONDS: float = 1.0
    WS_RECONNECT_MAX_DELAY_SECONDS: float = 30.0
    WS_MAX_RECONNECT_ATTEMPTS: int = 10
    PING_INTERVAL_SECONDS: float = 20.0
    PING_TIMEOUT_SECONDS: float = 10.0

    # Candle Engine
    PRIMARY_TIMEFRAME: str = "1m"
    ENABLED_TIMEFRAMES: list[str] | str = ["1m", "5m", "15m", "1h", "4h", "1d"]

    # Risk Engine Limits
    MAX_RISK_PER_TRADE_PCT: float = 0.01
    MAX_PORTFOLIO_EXPOSURE_PCT: float = 0.20
    MAX_DAILY_LOSS_PCT: float = 0.03
    MAX_DRAWDOWN_LIMIT_PCT: float = 0.10
    CIRCUIT_BREAKER_STALE_SECS: float = 30.0

    @field_validator("APP_PORT", "BRIDGE_PORT", mode="after")
    @classmethod
    def validate_port(cls, v: int) -> int:
        if not (1 <= v <= 65535):
            raise ValueError(f"Port must be between 1 and 65535, got {v}")
        return v

    @field_validator("BRIDGE_HOST", mode="after")
    @classmethod
    def validate_bridge_host(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        if clean == "[::1]":
            clean = "::1"
        if clean not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError(f"BRIDGE_HOST must be a loopback address (127.0.0.1, ::1, or localhost), got {v!r}")
        return clean

    @field_validator("BRIDGE_REQUEST_TIMEOUT_SECONDS", mode="after")
    @classmethod
    def validate_bridge_timeout(cls, v: float) -> float:
        if math.isnan(v) or math.isinf(v) or v <= 0.0 or v > 60.0:
            raise ValueError(f"BRIDGE_REQUEST_TIMEOUT_SECONDS must be finite and in (0, 60], got {v}")
        return v

    @field_validator("BRIDGE_MAX_RESPONSE_BYTES", mode="after")
    @classmethod
    def validate_bridge_max_bytes(cls, v: int) -> int:
        if v < 1024 or v > 10_485_760:
            raise ValueError(f"BRIDGE_MAX_RESPONSE_BYTES must be between 1024 and 10485760, got {v}")
        return v

    @field_validator("BRIDGE_RATE_LIMIT_RPM", mode="after")
    @classmethod
    def validate_bridge_rate_limit(cls, v: int) -> int:
        if v < 1 or v > 6000:
            raise ValueError(f"BRIDGE_RATE_LIMIT_RPM must be between 1 and 6000, got {v}")
        return v

    @field_validator("BRIDGE_ALLOWED_HOSTS", mode="after")
    @classmethod
    def parse_bridge_allowed_hosts(cls, v: list[str] | str) -> list[str]:
        items = [s.strip().lower() for s in v.split(",") if s.strip()] if isinstance(v, str) else [str(s).strip().lower() for s in v if str(s).strip()]
        allowed_loopback = {"127.0.0.1", "localhost", "::1", "[::1]"}
        for item in items:
            if item not in allowed_loopback:
                raise ValueError(f"BRIDGE_ALLOWED_HOSTS permits only loopback hosts, got {item!r}")
        return items or ["127.0.0.1", "localhost", "[::1]"]

    @field_validator(
        "MAX_RISK_PER_TRADE_PCT",
        "MAX_PORTFOLIO_EXPOSURE_PCT",
        "MAX_DAILY_LOSS_PCT",
        "MAX_DRAWDOWN_LIMIT_PCT",
        mode="after",
    )
    @classmethod
    def validate_risk_pct(cls, v: float) -> float:
        if math.isnan(v) or math.isinf(v) or v <= 0.0 or v > 2.0:
            raise ValueError(f"Risk percentage limit must be finite and in (0.0, 2.0], got {v}")
        return v

    @field_validator("STALE_DATA_THRESHOLD_SECONDS", "CIRCUIT_BREAKER_STALE_SECS", mode="after")
    @classmethod
    def validate_positive_duration(cls, v: float) -> float:
        if math.isnan(v) or math.isinf(v) or v <= 0.0:
            raise ValueError(f"Duration threshold must be a finite positive number, got {v}")
        return v

    @field_validator("DEFAULT_SYMBOLS", mode="after")
    @classmethod
    def parse_symbols(cls, v: list[str] | str) -> list[str]:
        if isinstance(v, str):
            return [s.strip().upper() for s in v.split(",") if s.strip()]
        return [s.upper() for s in v]

    @field_validator("ENABLED_TIMEFRAMES", mode="after")
    @classmethod
    def parse_timeframes(cls, v: list[str] | str) -> list[str]:
        if isinstance(v, str):
            return [tf.strip() for tf in v.split(",") if tf.strip()]
        return v

    @field_validator("ENFORCE_RISK_TOKENS", mode="after")
    @classmethod
    def validate_enforce_risk_tokens(cls, v: bool) -> bool:
        """Fail closed if any environment variable or config attempts to disable risk tokens."""
        if v is not True:
            raise ValueError(
                "SECURITY VIOLATION: ENFORCE_RISK_TOKENS cannot be disabled via configuration or environment variables."
            )
        return True

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def is_testing(self) -> bool:
        return self.ENVIRONMENT == "test"


# Global singleton instance
settings = Settings()
