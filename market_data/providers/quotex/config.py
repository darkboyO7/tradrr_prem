"""Quotex Provider Configuration.

Adheres to Directive Section 5.2:
- Secure configuration mechanism.
- Never hardcodes credentials or passwords.
- Disabled by default until explicitly enabled by operator.
"""

from __future__ import annotations

import os
from pydantic import BaseModel, Field

from core.storage_paths import PROD_DATA_DIR, get_quotex_import_dir


def _default_quotex_import_dir() -> str:
    resolved_dir = get_quotex_import_dir()
    return str(resolved_dir) if resolved_dir is not None else str(PROD_DATA_DIR / "universe" / "quotex")


class QuotexProviderConfig(BaseModel):
    """Configuration schema for Quotex integration."""

    enabled: bool = Field(default=False, description="Must remain False by default.")
    data_mode: str = Field(default="IMPORT", description="'IMPORT' for compliant CSV/JSON import; direct is unsupported.")
    import_directory: str = Field(default_factory=_default_quotex_import_dir)
    stale_threshold_seconds: float = Field(default=30.0, ge=5.0)
    enforce_strict_quarantine: bool = Field(default=True, description="Enforces execution quarantine for all Quotex assets.")
    api_endpoint: str | None = Field(default=None, description="Explicitly unsupported.")
    official_api_documented: bool = Field(default=False, description="No official Quotex public REST/WS API exists.")
    authorized_live_mode_available: bool = Field(default=False, description="Authorized live feed unavailable.")

    @classmethod
    def from_env(cls) -> QuotexProviderConfig:
        """Load configuration from environment variables with safe defaults."""
        enabled_raw = os.getenv("JARVIS_QUOTEX_ENABLED", "false").lower() in ("true", "1", "yes")
        data_mode = os.getenv("JARVIS_QUOTEX_DATA_MODE", "IMPORT").upper()
        env_dir = os.getenv("JARVIS_QUOTEX_IMPORT_DIR", "").strip()
        resolved_dir = get_quotex_import_dir()
        import_dir = env_dir or (str(resolved_dir) if resolved_dir is not None else str(PROD_DATA_DIR / "universe" / "quotex"))
        stale_thresh = float(os.getenv("JARVIS_QUOTEX_STALE_THRESHOLD", "30.0"))

        return cls(
            enabled=enabled_raw,
            data_mode=data_mode,
            import_directory=import_dir,
            stale_threshold_seconds=stale_thresh,
            enforce_strict_quarantine=True,
            api_endpoint=None,
            official_api_documented=False,
            authorized_live_mode_available=False,
        )
