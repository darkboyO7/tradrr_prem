"""Centralized, Subprocess-Safe Storage Path Resolution and Isolation Enforcement.

Establishes deterministic path injection across direct constructors, environment
variables, and spawned subprocesses while preserving pytest monkeypatch overrides
and failing closed against unintended production ledger/database writes during
isolated runs.
"""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PROD_DATA_DIR = (REPO_ROOT / "data").resolve()
PROD_LOGS_DIR = (REPO_ROOT / "logs").resolve()
PROD_MODELS_DIR = (REPO_ROOT / "models_store").resolve()
PROD_REPORTS_DIR = (REPO_ROOT / "reports").resolve()


def resolve_default_research_root() -> Path:
    """Resolve external research root portably without breaking existing dev data.

    Precedence:
    1. ``JARVIS_NEURAL_RESEARCH_ROOT`` environment variable.
    2. Existing legacy dev path ``D:\\ant_neural_research`` (preserves Stage 20-29 data).
    3. Per-user platform data dir (no developer-specific drive required on installed hosts).
    """
    env_override = os.environ.get("JARVIS_NEURAL_RESEARCH_ROOT", "").strip()
    if env_override:
        return Path(env_override)
    legacy_dev_root = Path(r"D:\ant_neural_research")
    if legacy_dev_root.exists():
        return legacy_dev_root
    if os.name == "nt":
        local_appdata = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        return local_appdata / "TradingIntelligencePlatform" / "research"
    return Path.home() / ".local" / "share" / "TradingIntelligencePlatform" / "research"


def _safe_resolve(path_val: Path | str) -> Path:
    try:
        return Path(path_val).resolve()
    except Exception:
        return Path(path_val)


def paths_equal(a: Path | str | None, b: Path | str | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return _safe_resolve(a) == _safe_resolve(b)


def is_subpath_of(path_val: Path | str, root_val: Path | str) -> bool:
    p = _safe_resolve(path_val)
    r = _safe_resolve(root_val)
    return p == r or r in p.parents


def _env_path(key: str) -> Path | None:
    raw = os.environ.get(key, "").strip()
    return Path(raw) if raw else None


def get_storage_root() -> Path | None:
    return _env_path("JARVIS_STORAGE_ROOT")


def get_data_root() -> Path | None:
    explicit = _env_path("JARVIS_DATA_DIR")
    if explicit is not None:
        return explicit
    root = get_storage_root()
    return (root / "data") if root is not None else None


def get_logs_root() -> Path | None:
    explicit = _env_path("JARVIS_LOG_DIR")
    if explicit is not None:
        return explicit
    root = get_storage_root()
    return (root / "logs") if root is not None else None


def get_paper_trading_dir() -> Path | None:
    explicit = _env_path("JARVIS_PAPER_TRADING_DIR")
    if explicit is not None:
        return explicit
    data_root = get_data_root()
    return (data_root / "paper_trading") if data_root is not None else None


def get_ledger_dir() -> Path | None:
    explicit = _env_path("JARVIS_LEDGER_DIR")
    if explicit is not None:
        return explicit
    data_root = get_data_root()
    return (data_root / "ledger") if data_root is not None else None


def get_universe_dir() -> Path | None:
    explicit = _env_path("JARVIS_UNIVERSE_DIR")
    if explicit is not None:
        return explicit
    data_root = get_data_root()
    return (data_root / "universe") if data_root is not None else None


def get_quotex_import_dir() -> Path | None:
    explicit = _env_path("JARVIS_QUOTEX_IMPORT_DIR")
    if explicit is not None:
        return explicit
    u_dir = get_universe_dir()
    return (u_dir / "quotex") if u_dir is not None else None


def get_learning_dir() -> Path | None:
    explicit = _env_path("JARVIS_LEARNING_DIR")
    if explicit is not None:
        return explicit
    data_root = get_data_root()
    return (data_root / "learning") if data_root is not None else None


def get_snapshot_dir() -> Path | None:
    explicit = _env_path("JARVIS_SNAPSHOT_DIR") or _env_path("SNAPSHOT_DIR")
    if explicit is not None:
        return explicit
    data_root = get_data_root()
    return (data_root / "snapshots") if data_root is not None else None


def get_recovery_dir() -> Path | None:
    explicit = _env_path("JARVIS_RECOVERY_DIR")
    if explicit is not None:
        return explicit
    data_root = get_data_root()
    return (data_root / "recovery") if data_root is not None else None


def get_security_dir() -> Path | None:
    explicit = _env_path("JARVIS_SECURITY_DIR")
    if explicit is not None:
        return explicit
    data_root = get_data_root()
    return (data_root / "security") if data_root is not None else None


def get_forex_dir() -> Path | None:
    explicit = _env_path("JARVIS_FOREX_DIR")
    if explicit is not None:
        return explicit
    return get_paper_trading_dir()


def get_forex_ledger_dir() -> Path | None:
    explicit = _env_path("JARVIS_FOREX_LEDGER_DIR")
    if explicit is not None:
        return explicit
    return get_ledger_dir()


def get_research_dir() -> Path | None:
    explicit = _env_path("JARVIS_RESEARCH_DIR")
    if explicit is not None:
        return explicit
    data_root = get_data_root()
    return (data_root / "research") if data_root is not None else None


def get_bridge_dir() -> Path | None:
    explicit = _env_path("JARVIS_BRIDGE_DIR")
    if explicit is not None:
        return explicit
    data_root = get_data_root()
    return (data_root / "bridge") if data_root is not None else None


def get_exports_dir() -> Path | None:
    explicit = _env_path("JARVIS_EXPORTS_DIR")
    if explicit is not None:
        return explicit
    data_root = get_data_root()
    return (data_root / "exports") if data_root is not None else None


def get_reports_dir() -> Path | None:
    explicit = _env_path("JARVIS_REPORTS_DIR")
    if explicit is not None:
        return explicit
    root = get_storage_root()
    return (root / "reports") if root is not None else None


def resolve_storage_path(
    explicit_path: Path | str | None,
    *,
    current_module_path: Path | str | None = None,
    repo_default_path: Path | str,
    priority_env_file_vars: tuple[str, ...] = (),
    fallback_env_file_vars: tuple[str, ...] = (),
    env_dir_resolver: Callable[[], Path | None] | None = None,
    filename: str | None = None,
) -> Path:
    """Resolve effective storage path with deterministic precedence.

    Precedence:
    1. Explicit constructor/function argument.
    2. Explicit dynamic `JARVIS_*` file env vars (`priority_env_file_vars`).
    3. Non-default monkeypatched module/settings attributes (`current_module_path != repo_default_path`).
    4. Secondary env file vars (`fallback_env_file_vars`).
    5. Domain/root directory env resolver (`env_dir_resolver() / filename`).
    6. `repo_default_path`.
    """
    if explicit_path is not None:
        return Path(explicit_path)

    for key in priority_env_file_vars:
        env_p = _env_path(key)
        if env_p is not None:
            return env_p

    if current_module_path is not None and not paths_equal(current_module_path, repo_default_path):
        return Path(current_module_path)

    for key in fallback_env_file_vars:
        env_p = _env_path(key)
        if env_p is not None:
            return env_p

    if env_dir_resolver is not None:
        resolved_dir = env_dir_resolver()
        if resolved_dir is not None:
            return (resolved_dir / filename) if filename else resolved_dir

    return Path(repo_default_path)


def resolve_replay_db_path(
    explicit_path: Path | str | None = None,
    *,
    settings_path: Path | str | None = None,
) -> Path:
    return resolve_storage_path(
        explicit_path,
        current_module_path=settings_path,
        repo_default_path=PROD_DATA_DIR / "paper_trading" / "token_replay.db",
        priority_env_file_vars=("JARVIS_REPLAY_DB_PATH",),
        fallback_env_file_vars=("RISK_TOKEN_REPLAY_DB_PATH",),
        env_dir_resolver=get_paper_trading_dir,
        filename="token_replay.db",
    )


def resolve_risk_secret_file(
    explicit_path: Path | str | None = None,
    *,
    settings_path: Path | str | None = None,
) -> Path:
    return resolve_storage_path(
        explicit_path,
        current_module_path=settings_path,
        repo_default_path=PROD_DATA_DIR / "security" / "risk_token.key",
        priority_env_file_vars=("JARVIS_RISK_SECRET_FILE",),
        fallback_env_file_vars=("RISK_TOKEN_SECRET_FILE",),
        env_dir_resolver=get_security_dir,
        filename="risk_token.key",
    )


def resolve_ledger_file(
    explicit_path: Path | str | None = None,
    *,
    current_module_path: Path | str | None = None,
    storage_dir: Path | str | None = None,
) -> Path:
    if explicit_path is not None:
        return Path(explicit_path)
    if storage_dir is not None:
        return Path(storage_dir) / "prediction_outcomes.jsonl"
    return resolve_storage_path(
        None,
        current_module_path=current_module_path,
        repo_default_path=PROD_DATA_DIR / "ledger" / "prediction_outcomes.jsonl",
        priority_env_file_vars=("JARVIS_OUTCOMES_LEDGER_PATH",),
        env_dir_resolver=get_ledger_dir,
        filename="prediction_outcomes.jsonl",
    )


def resolve_pending_ledger_file(
    explicit_path: Path | str | None = None,
    *,
    current_module_path: Path | str | None = None,
    storage_dir: Path | str | None = None,
) -> Path:
    if explicit_path is not None:
        return Path(explicit_path)
    if storage_dir is not None:
        return Path(storage_dir) / "pending_predictions.jsonl"
    return resolve_storage_path(
        None,
        current_module_path=current_module_path,
        repo_default_path=PROD_DATA_DIR / "ledger" / "pending_predictions.jsonl",
        priority_env_file_vars=("JARVIS_PENDING_LEDGER_PATH",),
        env_dir_resolver=get_ledger_dir,
        filename="pending_predictions.jsonl",
    )


def resolve_paper_file(
    filename: str,
    explicit_path: Path | str | None = None,
    *,
    current_module_path: Path | str | None = None,
    storage_dir: Path | str | None = None,
) -> Path:
    if explicit_path is not None:
        return Path(explicit_path)
    if storage_dir is not None:
        return Path(storage_dir) / filename
    return resolve_storage_path(
        None,
        current_module_path=current_module_path,
        repo_default_path=PROD_DATA_DIR / "paper_trading" / filename,
        env_dir_resolver=get_paper_trading_dir,
        filename=filename,
    )


def resolve_paper_dir(
    explicit_dir: Path | str | None = None,
    *,
    current_module_path: Path | str | None = None,
) -> Path:
    return resolve_storage_path(
        explicit_dir,
        current_module_path=current_module_path,
        repo_default_path=PROD_DATA_DIR / "paper_trading",
        env_dir_resolver=get_paper_trading_dir,
        filename=None,
    )


def resolve_desktop_log_path(current_module_path: Path | str | None = None) -> Path:
    return resolve_storage_path(
        None,
        current_module_path=current_module_path,
        repo_default_path=PROD_LOGS_DIR / "desktop_app.log",
        priority_env_file_vars=("JARVIS_DESKTOP_LOG_PATH",),
        env_dir_resolver=get_logs_root,
        filename="desktop_app.log",
    )


def resolve_desktop_lock_path(current_module_path: Path | str | None = None) -> Path:
    return resolve_storage_path(
        None,
        current_module_path=current_module_path,
        repo_default_path=PROD_DATA_DIR / ".desktop_app.lock",
        priority_env_file_vars=("JARVIS_DESKTOP_LOCK_PATH",),
        env_dir_resolver=get_data_root,
        filename=".desktop_app.lock",
    )


def assert_isolated_storage_write(target_path: Path | str) -> None:
    """Fail closed if an isolated run or test attempts to write to repo production paths."""
    if os.environ.get("ALLOW_PRODUCTION_FILE_MUTATION_IN_TEST", "").strip() in ("1", "true", "yes"):
        return

    enforce_isolated = os.environ.get("JARVIS_ENFORCE_ISOLATED_STORAGE", "").strip() in ("1", "true", "yes")
    in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
    has_root_override = get_storage_root() is not None or get_data_root() is not None
    if not (enforce_isolated or in_pytest or has_root_override):
        return

    if is_subpath_of(target_path, PROD_DATA_DIR) or is_subpath_of(target_path, PROD_LOGS_DIR) or is_subpath_of(target_path, PROD_MODELS_DIR):
        raise PermissionError(
            f"TEST ISOLATION VIOLATION (STORAGE ISOLATION VIOLATION): Refusing to write to production path '{target_path}' "
            "while isolated storage enforcement is active."
        )


def build_isolated_storage_env(
    root_dir: Path | str,
    *,
    enforce_strict: bool = True,
    models_dir: Path | str | None = None,
    risk_secret_key: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build a complete environment variable mapping isolating every JARVIS store under root_dir."""
    root = Path(root_dir).resolve()
    data_dir = root / "data"
    logs_dir = root / "logs"
    reports_dir = root / "reports"
    paper_dir = data_dir / "paper_trading"
    ledger_dir = data_dir / "ledger"
    universe_dir = data_dir / "universe"
    quotex_dir = universe_dir / "quotex"
    learning_dir = data_dir / "learning"
    snapshots_dir = data_dir / "snapshots"
    recovery_dir = data_dir / "recovery"
    security_dir = data_dir / "security"
    bridge_dir = data_dir / "bridge"
    research_dir = data_dir / "research"
    exports_dir = data_dir / "exports"
    effective_models = Path(models_dir).resolve() if models_dir else (root / "models_store")
    sqlite_db = data_dir / "trading.db"
    replay_db = paper_dir / "token_replay.db"
    secret_file = security_dir / "risk_token.key"

    env_map: dict[str, str] = {
        "JARVIS_STORAGE_ROOT": str(root),
        "JARVIS_DATA_DIR": str(data_dir),
        "JARVIS_LOG_DIR": str(logs_dir),
        "JARVIS_REPORTS_DIR": str(reports_dir),
        "JARVIS_EXPORTS_DIR": str(exports_dir),
        "JARVIS_PAPER_TRADING_DIR": str(paper_dir),
        "JARVIS_LEDGER_DIR": str(ledger_dir),
        "JARVIS_OUTCOMES_LEDGER_PATH": str(ledger_dir / "prediction_outcomes.jsonl"),
        "JARVIS_PENDING_LEDGER_PATH": str(ledger_dir / "pending_predictions.jsonl"),
        "JARVIS_UNIVERSE_DIR": str(universe_dir),
        "JARVIS_QUOTEX_IMPORT_DIR": str(quotex_dir),
        "JARVIS_UNIVERSE_SYNC_LOG_PATH": str(universe_dir / "universe_sync_log.jsonl"),
        "JARVIS_LEARNING_DIR": str(learning_dir),
        "JARVIS_SNAPSHOT_DIR": str(snapshots_dir),
        "SNAPSHOT_DIR": str(snapshots_dir),
        "JARVIS_RECOVERY_DIR": str(recovery_dir),
        "JARVIS_SECURITY_DIR": str(security_dir),
        "JARVIS_BRIDGE_DIR": str(bridge_dir),
        "JARVIS_RESEARCH_DIR": str(research_dir),
        "JARVIS_FOREX_DIR": str(paper_dir),
        "JARVIS_FOREX_LEDGER_DIR": str(ledger_dir),
        "JARVIS_REPLAY_DB_PATH": str(replay_db),
        "RISK_TOKEN_REPLAY_DB_PATH": str(replay_db),
        "JARVIS_RISK_SECRET_FILE": str(secret_file),
        "RISK_TOKEN_SECRET_FILE": str(secret_file),
        "JARVIS_DESKTOP_LOCK_PATH": str(data_dir / ".desktop_app.lock"),
        "JARVIS_DESKTOP_LOG_PATH": str(logs_dir / "desktop_app.log"),
        "JARVIS_MODELS_DIR": str(effective_models),
        "MODEL_STORAGE_DIR": str(effective_models),
        "JARVIS_SQLITE_DB_PATH": str(sqlite_db),
        "DATABASE_URL": f"sqlite+aiosqlite:///{sqlite_db.as_posix()}",
        "JARVIS_ENFORCE_ISOLATED_STORAGE": "1" if enforce_strict else "0",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if risk_secret_key is not None:
        env_map["RISK_TOKEN_SECRET_KEY"] = risk_secret_key
    if extra:
        env_map.update(extra)
    return env_map
