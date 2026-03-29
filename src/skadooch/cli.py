from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

import typer

from skadooch.config import Settings
from skadooch.data.historical import load_market_snapshots, load_snapshots_from_csv
from skadooch.data.kraken import KrakenCliClient
from skadooch.execution.paper import InMemoryPaperBroker
from skadooch.execution.sandbox import SandboxExecutor
from skadooch.ledger.store import LedgerStore
from skadooch.pipeline import BacktestEngine, PipelineConfig, TradingPipeline
from skadooch.reporting.daily import ReportBuilder
from skadooch.risk.engine import RiskConfig
from skadooch.scheduler import AutonomousScheduler, SchedulerConfig
from skadooch.schemas.models import to_dict
from skadooch.service import create_app
from skadooch.strategy.engine import StrategyConfig


app = typer.Typer(add_completion=False, no_args_is_help=True)


def _settings() -> Settings:
    return Settings()


def _default_ledger() -> LedgerStore:
    settings = _settings()
    return LedgerStore(settings.ledger_path, settings.artifact_dir)


def _strategy_config(settings: Settings) -> StrategyConfig:
    return StrategyConfig(benchmark_symbol=settings.benchmark_symbol)


def _risk_config(settings: Settings) -> RiskConfig:
    return RiskConfig(
        allow_live=settings.max_real_risk > 0,
        total_exposure_cap=settings.total_exposure_cap,
        max_symbol_weight=settings.max_symbol_weight,
        drawdown_kill_switch_pct=settings.drawdown_kill_switch_pct,
        daily_loss_limit_pct=settings.daily_loss_limit_pct,
    )


def _kraken_client(settings: Settings) -> KrakenCliClient:
    return KrakenCliClient(
        command=settings.kraken_command,
        wsl_distro=settings.wsl_distro if settings.runtime == "local-wsl" else None,
    )


def _prism_client(settings: Settings) -> Any:
    if not settings.prism_api_key:
        return None
    from skadooch.data.prism import PrismClient
    return PrismClient(api_key=settings.prism_api_key, base_url=settings.prism_base_url)


def _load_market_input(market: list[str], csv: Path | None, symbol: str) -> dict:
    if market:
        return load_market_snapshots(market)
    if csv is None:
        raise typer.BadParameter("Provide either --market SYMBOL=path or --csv plus --symbol.")
    return {symbol: load_snapshots_from_csv(csv, symbol=symbol)}


def _build_pipeline() -> TradingPipeline:
    settings = _settings()
    return TradingPipeline(
        config=PipelineConfig(),
        strategy_config=_strategy_config(settings),
        risk_config=_risk_config(settings),
        ledger=_default_ledger(),
        paper_broker=InMemoryPaperBroker(),
        sandbox_executor=SandboxExecutor(
            wallet_address=settings.wallet_address,
            artifact_dir=settings.artifact_dir,
            chain_id=settings.chain_id,
            risk_router_address=settings.risk_router_address,
            private_key=settings.private_key,
        ),
    )


def _setup_logging(verbose: bool = False, log_file: Path | None = None) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(str(log_file), encoding="utf-8"))
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True,
    )


# ═══════════════════════════════════════════════════════════
# AUTONOMOUS TRADING COMMAND (PRIMARY)
# ═══════════════════════════════════════════════════════════

@app.command("run")
def run_agent(
    mode: str = typer.Option("paper", help="Trading mode: paper, live, or sandbox"),
    interval: int = typer.Option(300, help="Cycle interval in seconds (default 5 min)"),
    pairs: str = typer.Option("BTCUSD,ETHUSD,SOLUSD", help="Comma-separated trading pairs"),
    cash: float = typer.Option(10_000.0, help="Starting cash for paper trading"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
    log_file: Path | None = typer.Option(None, help="Path to log file"),
):
    """🚀 Start the autonomous trading agent."""
    _setup_logging(verbose, log_file)

    settings = _settings()
    symbols = [p.strip() for p in pairs.split(",")]

    scheduler = AutonomousScheduler(
        config=SchedulerConfig(
            mode=mode,
            cycle_interval_seconds=interval,
            symbols=symbols,
            starting_cash=cash,
            artifact_dir=settings.artifact_dir,
            report_dir=settings.report_dir,
        ),
        strategy_config=_strategy_config(settings),
        risk_config=_risk_config(settings),
        kraken_client=_kraken_client(settings),
        ledger=_default_ledger(),
        sandbox_executor=SandboxExecutor(
            wallet_address=settings.wallet_address,
            artifact_dir=settings.artifact_dir,
            chain_id=settings.chain_id,
            risk_router_address=settings.risk_router_address,
            private_key=settings.private_key,
        ) if mode == "sandbox" else None,
        prism_client=_prism_client(settings),
    )
    scheduler.run()


# ═══════════════════════════════════════════════════════════
# STATUS COMMAND
# ═══════════════════════════════════════════════════════════

@app.command("status")
def show_status():
    """📊 Show current portfolio status and recent performance."""
    settings = _settings()
    ledger = _default_ledger()
    state = ledger.load_portfolio_state()
    if state is None:
        typer.echo(json.dumps({"status": "no portfolio state found — run 'skadooch run' first"}))
        return
    typer.echo(json.dumps(state, indent=2))


# ═══════════════════════════════════════════════════════════
# BACKTEST COMMAND
# ═══════════════════════════════════════════════════════════

@app.command("backtest")
def backtest(
    market: list[str] = typer.Option(None, help="Repeatable SYMBOL=path market spec."),
    csv: Path | None = typer.Option(None, exists=True),
    symbol: str = typer.Option("BTCUSD"),
    initial_cash: float = 10_000.0,
):
    """📈 Run a historical backtest."""
    snapshots = _load_market_input(market, csv, symbol)
    settings = _settings()
    engine = BacktestEngine(_strategy_config(settings), _risk_config(settings))
    result = engine.run(snapshots=snapshots, initial_cash=initial_cash)
    typer.echo(json.dumps(to_dict(result)))


# ═══════════════════════════════════════════════════════════
# CYCLE COMMANDS (LEGACY)
# ═══════════════════════════════════════════════════════════

@app.command("paper-cycle")
def paper_cycle(
    market: list[str] = typer.Option(None, help="Repeatable SYMBOL=path market spec."),
    csv: Path | None = typer.Option(None, exists=True),
    symbol: str = typer.Option("BTCUSD"),
):
    """Run a single paper trading cycle from CSV data."""
    snapshots = _load_market_input(market, csv, symbol)
    pipeline = _build_pipeline()
    typer.echo(json.dumps(to_dict(pipeline.run_paper_cycle(snapshots))))


@app.command("sandbox-cycle")
def sandbox_cycle(
    market: list[str] = typer.Option(None, help="Repeatable SYMBOL=path market spec."),
    csv: Path | None = typer.Option(None, exists=True),
    symbol: str = typer.Option("BTCUSD"),
):
    """Run a single sandbox cycle from CSV data."""
    snapshots = _load_market_input(market, csv, symbol)
    pipeline = _build_pipeline()
    typer.echo(json.dumps(to_dict(pipeline.run_sandbox_cycle(snapshots))))


# ═══════════════════════════════════════════════════════════
# REPORTING COMMANDS
# ═══════════════════════════════════════════════════════════

@app.command("report-daily")
def report_daily():
    """📋 Generate daily performance report."""
    settings = _settings()
    ledger = _default_ledger()
    report = ReportBuilder(ledger=ledger, report_dir=settings.report_dir).build(mode="sandbox")
    typer.echo(json.dumps(to_dict(report)))


@app.command("sync-reputation")
def sync_reputation():
    """🔗 Generate reputation sync payload for ERC-8004."""
    settings = _settings()
    ledger = _default_ledger()
    report = ReportBuilder(ledger=ledger, report_dir=settings.report_dir).build(mode="sandbox")
    payload = {
        "agent_id": settings.agent_name,
        "pnl": report.total_realized_pnl + report.total_unrealized_pnl,
        "drawdown": report.max_drawdown,
        "validation_score": report.validation_score,
        "validation_count": len(report.artifacts),
        "status": "pending-chain-config",
    }
    typer.echo(json.dumps(payload))


# ═══════════════════════════════════════════════════════════
# API SERVER
# ═══════════════════════════════════════════════════════════

@app.command("serve-api")
def serve_api(host: str = "127.0.0.1", port: int = 8000):
    """🌐 Start the FastAPI dashboard server."""
    import uvicorn
    uvicorn.run(create_app(), host=host, port=port)


# ═══════════════════════════════════════════════════════════
# KRAKEN CLI TEST
# ═══════════════════════════════════════════════════════════

@app.command("test-kraken")
def test_kraken():
    """🔧 Test Kraken CLI connectivity."""
    _setup_logging(verbose=True)
    settings = _settings()
    client = _kraken_client(settings)
    try:
        status = client.status()
        typer.echo(f"✅ Kraken CLI status: {json.dumps(status)}")
    except Exception as exc:
        typer.echo(f"❌ Kraken CLI error: {exc}")
        raise typer.Exit(1) from exc

    try:
        ticker = client.ticker("BTCUSD")
        typer.echo(f"✅ BTC ticker: {json.dumps(ticker)}")
    except Exception as exc:
        typer.echo(f"❌ Ticker error: {exc}")

if __name__ == "__main__":
    app()
