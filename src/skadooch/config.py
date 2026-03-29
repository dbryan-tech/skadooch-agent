from __future__ import annotations

from dataclasses import dataclass, field
from os import getenv
from pathlib import Path


def _env_str(name: str, default: str) -> str:
    return getenv(name, default)


def _env_optional(name: str) -> str | None:
    return getenv(name) or None


def _env_float(name: str, default: str) -> float:
    return float(getenv(name, default))


def _env_int(name: str, default: str) -> int:
    return int(getenv(name, default))


def _env_path(name: str, default: str) -> Path:
    return Path(getenv(name, default))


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
    total_exposure_cap: float = field(default_factory=lambda: _env_float("SKADOOCH_TOTAL_EXPOSURE_CAP", "0.72"))
    max_symbol_weight: float = field(default_factory=lambda: _env_float("SKADOOCH_MAX_SYMBOL_WEIGHT", "0.30"))
    drawdown_kill_switch_pct: float = field(
        default_factory=lambda: _env_float("SKADOOCH_DRAWDOWN_KILL_SWITCH_PCT", "0.08")
    )
    daily_loss_limit_pct: float = field(
        default_factory=lambda: _env_float("SKADOOCH_DAILY_LOSS_LIMIT_PCT", "0.03")
    )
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
    ledger_path: Path = field(default_factory=lambda: _env_path("SKADOOCH_LEDGER_PATH", ".data/ledger.sqlite"))
    artifact_dir: Path = field(default_factory=lambda: _env_path("SKADOOCH_ARTIFACT_DIR", "artifacts"))
    report_dir: Path = field(default_factory=lambda: _env_path("SKADOOCH_REPORT_DIR", "reports"))
