from __future__ import annotations

from dataclasses import dataclass, field
from os import getenv
from pathlib import Path

_env_path = Path(".env")
if _env_path.exists():
    with open(_env_path, "r", encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _v = _line.split("=", 1)
                import os
                os.environ.setdefault(_k.strip(), _v.strip())


def _env_str(name: str, default: str) -> str:
    return getenv(name, default)


def _env_optional(name: str) -> str | None:
    return getenv(name) or None


def _env_float(name: str, default: str) -> float:
    return float(getenv(name, default))


def _env_int(name: str, default: str) -> int:
    return int(getenv(name, default))


def _env_as_path(name: str, default: str) -> Path:
    return Path(getenv(name, default))


def _env_list(name: str, default: str) -> list[str]:
    raw = getenv(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(slots=True)
class Settings:
    agent_name: str = field(default_factory=lambda: _env_str("SKADOOCH_AGENT_NAME", "Skadooch"))
    project_name: str = field(default_factory=lambda: _env_str("SKADOOCH_PROJECT_NAME", "Skadooch"))
    wallet_address: str = field(
        default_factory=lambda: _env_str(
            "SKADOOCH_WALLET_ADDRESS",
            "0x23327E2aA97f97893D583A97BB997e458713276b",
        )
    )
    social_handle: str = field(default_factory=lambda: _env_str("SKADOOCH_SOCIAL_HANDLE", "@bryan_llc14224"))
    mode: str = field(default_factory=lambda: _env_str("SKADOOCH_MODE", "sandbox"))
    max_real_risk: float = field(default_factory=lambda: _env_float("SKADOOCH_MAX_REAL_RISK", "0"))
    runtime: str = field(default_factory=lambda: _env_str("SKADOOCH_RUNTIME", "local-wsl"))
    kraken_command: str = field(default_factory=lambda: _env_str("SKADOOCH_KRAKEN_COMMAND", "kraken"))
    wsl_distro: str = field(default_factory=lambda: _env_str("SKADOOCH_WSL_DISTRO", "Ubuntu"))
    private_key: str | None = field(default_factory=lambda: _env_optional("SKADOOCH_PRIVATE_KEY"))
    prism_api_key: str | None = field(default_factory=lambda: _env_optional("SKADOOCH_PRISM_API_KEY"))
    prism_base_url: str = field(default_factory=lambda: _env_str("SKADOOCH_PRISM_BASE_URL", "https://api.prismapi.ai"))
    benchmark_symbol: str = field(default_factory=lambda: _env_str("SKADOOCH_BENCHMARK_SYMBOL", "BTCUSD"))
    mt5_login: int | None = field(default_factory=lambda: _env_int("MT5_LOGIN", "0") or None)
    mt5_password: str | None = field(default_factory=lambda: _env_optional("MT5_PASSWORD"))
    mt5_server: str | None = field(default_factory=lambda: _env_optional("MT5_SERVER"))
    mt5_profile: str = field(default_factory=lambda: _env_str("SKADOOCH_MT5_PROFILE", "safe"))
    mt5_symbols: list[str] = field(
        default_factory=lambda: _env_list(
            "SKADOOCH_MT5_SYMBOLS",
            "EURUSD,GBPUSD,USDJPY,USDCHF,USDCAD,AUDUSD,NZDUSD,XAUUSD,XAGUSD,XTIUSD,XBRUSD,US500,NAS100,US30,GER40,UK100,BTCUSD,ETHUSD",
        )
    )
    news_api_key: str | None = field(default_factory=lambda: _env_optional("NEWS_API_KEY"))
    mt5_leverage: float = field(default_factory=lambda: _env_float("MT5_LEVERAGE", "1000.0"))
    competition_mode: bool = field(default_factory=lambda: _env_str("SKADOOCH_COMPETITION_MODE", "true").lower() == "true")
    regime_interval_minutes: int = field(
        default_factory=lambda: _env_int("SKADOOCH_REGIME_INTERVAL_MINUTES", "5")
    )
    execution_interval_minutes: int = field(
        default_factory=lambda: _env_int("SKADOOCH_EXECUTION_INTERVAL_MINUTES", "1")
    )
    regime_window_size: int = field(default_factory=lambda: _env_int("SKADOOCH_REGIME_WINDOW_SIZE", "72"))
    execution_window_size: int = field(default_factory=lambda: _env_int("SKADOOCH_EXECUTION_WINDOW_SIZE", "288"))
    total_exposure_cap: float = field(default_factory=lambda: _env_float("SKADOOCH_TOTAL_EXPOSURE_CAP", "0.92"))
    max_symbol_weight: float = field(default_factory=lambda: _env_float("SKADOOCH_MAX_SYMBOL_WEIGHT", "0.35"))
    max_major_weight: float = field(default_factory=lambda: _env_float("SKADOOCH_MAX_MAJOR_WEIGHT", "0.40"))
    drawdown_kill_switch_pct: float = field(
        default_factory=lambda: _env_float("SKADOOCH_DRAWDOWN_KILL_SWITCH_PCT", "0.10")
    )
    daily_loss_limit_pct: float = field(
        default_factory=lambda: _env_float("SKADOOCH_DAILY_LOSS_LIMIT_PCT", "0.10")
    )
    execution_stale_after_seconds: int = field(
        default_factory=lambda: _env_int("SKADOOCH_EXECUTION_STALE_AFTER_SECONDS", "180")
    )
    regime_stale_after_seconds: int = field(
        default_factory=lambda: _env_int("SKADOOCH_REGIME_STALE_AFTER_SECONDS", "1800")
    )
    stale_position_timeout_minutes: int = field(
        default_factory=lambda: _env_int("SKADOOCH_STALE_POSITION_TIMEOUT_MINUTES", "90")
    )
    profit_target: float = field(default_factory=lambda: _env_float("SKADOOCH_PROFIT_TARGET", "1000000"))
    ui_refresh_ms: int = field(default_factory=lambda: _env_int("SKADOOCH_UI_REFRESH_MS", "2000"))
    chain_id: int = field(default_factory=lambda: _env_int("SKADOOCH_CHAIN_ID", "84532"))
    risk_router_address: str = field(
        default_factory=lambda: _env_str(
            "SKADOOCH_RISK_ROUTER_ADDRESS",
            "0x0000000000000000000000000000000000000000",
        )
    )
    identity_registry_address: str = field(
        default_factory=lambda: _env_str(
            "SKADOOCH_IDENTITY_REGISTRY_ADDRESS",
            "0x0000000000000000000000000000000000000000",
        )
    )
    validation_registry_address: str = field(
        default_factory=lambda: _env_str(
            "SKADOOCH_VALIDATION_REGISTRY_ADDRESS",
            "0x0000000000000000000000000000000000000000",
        )
    )
    reputation_registry_address: str = field(
        default_factory=lambda: _env_str(
            "SKADOOCH_REPUTATION_REGISTRY_ADDRESS",
            "0x0000000000000000000000000000000000000000",
        )
    )
    ledger_path: Path = field(default_factory=lambda: _env_as_path("SKADOOCH_LEDGER_PATH", ".data/ledger.sqlite"))
    artifact_dir: Path = field(default_factory=lambda: _env_as_path("SKADOOCH_ARTIFACT_DIR", "artifacts"))
    report_dir: Path = field(default_factory=lambda: _env_as_path("SKADOOCH_REPORT_DIR", "reports"))
    starting_cash: float = field(default_factory=lambda: _env_float("SKADOOCH_STARTING_CASH", "50000"))
