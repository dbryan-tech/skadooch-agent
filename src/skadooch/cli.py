from __future__ import annotations

import json
import logging
import os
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
from skadooch.pipeline import BacktestEngine, PipelineConfig, TradingPipeline, reset_mt5_session
from skadooch.reporting.daily import ReportBuilder
from skadooch.risk.engine import ContestEquityBand, ContestProfitLockBand, ContestThrottleBand, RiskConfig
from skadooch.scheduler import AutonomousScheduler, SchedulerConfig
from skadooch.schemas.models import to_dict
from skadooch.service import create_app
from skadooch.strategy.engine import StrategyConfig
from skadooch.learning.tuning import run_optimizer


app = typer.Typer(add_completion=False, no_args_is_help=True)

SAFE_MT5_SYMBOLS = ["EURUSD", "GBPUSD", "XAUUSD", "XTIUSD", "US500"]


def _settings() -> Settings:
    return Settings()


def _default_ledger() -> LedgerStore:
    settings = _settings()
    return LedgerStore(settings.ledger_path, settings.artifact_dir)


def _effective_mt5_profile(settings: Settings, mode_override: str | None = None) -> str:
    effective_mode = mode_override or getattr(settings, "mode", "")
    configured_profile = str(getattr(settings, "mt5_profile", "safe") or "safe").strip().lower()
    if not str(effective_mode).startswith("mt5"):
        return configured_profile
    if os.getenv("SKADOOCH_MT5_PROFILE"):
        return configured_profile
    return "contest"


def _strategy_config(settings: Settings, mode_override: str | None = None) -> StrategyConfig:
    effective_mode = mode_override or getattr(settings, "mode", "")
    if str(effective_mode).startswith("mt5") and _effective_mt5_profile(settings, effective_mode) == "contest":
        return StrategyConfig(
            benchmark_symbol=settings.benchmark_symbol,
            confluence_min_signals=3,
            min_buy_score=0.40,
            contest_choppy_probe_enabled=True,
            contest_choppy_probe_min_score=0.55,
            contest_choppy_probe_min_edge_bps=200.0,
            contest_choppy_probe_min_trend_quality=0.62,
            contest_choppy_probe_min_confluence=1,
            contest_choppy_probe_max_spread_bps=40.0,
        )
    return StrategyConfig(benchmark_symbol=settings.benchmark_symbol)


def _risk_config(settings: Settings, mode_override: str | None = None) -> RiskConfig:
    effective_mode = mode_override or getattr(settings, "mode", "")
    mt5_profile = _effective_mt5_profile(settings, effective_mode)
    total_exposure_cap = settings.total_exposure_cap
    max_symbol_weight = settings.max_symbol_weight
    drawdown_kill_switch_pct = settings.drawdown_kill_switch_pct
    daily_loss_limit_pct = settings.daily_loss_limit_pct
    notional_multiplier = 1.0
    profile = "default"
    max_positions = 15
    contest_active_symbol_cap = 0
    contest_equity_bands: list[ContestEquityBand] = []
    contest_drawdown_reduce_bands: list[ContestThrottleBand] = []
    contest_profit_lock_bands: list[ContestProfitLockBand] = []
    contest_force_flat_time_utc: str | None = None
    contest_friday_force_flat_time_utc: str | None = None
    contest_intraday_only = False

    if str(effective_mode).startswith("mt5") and mt5_profile == "safe":
        profile = "mt5_safe"
        total_exposure_cap = min(total_exposure_cap, 0.35)
        max_symbol_weight = min(max_symbol_weight, 0.15)
        drawdown_kill_switch_pct = min(drawdown_kill_switch_pct, 0.08)
        daily_loss_limit_pct = min(daily_loss_limit_pct, 0.05)
    elif str(effective_mode).startswith("mt5") and mt5_profile == "contest":
        profile = "mt5_contest"
        total_exposure_cap = 1.0
        max_symbol_weight = 1.0
        drawdown_kill_switch_pct = 0.20
        daily_loss_limit_pct = max(daily_loss_limit_pct, 0.20)
        max_positions = 3
        contest_active_symbol_cap = 3
        notional_multiplier = min(max(float(getattr(settings, "mt5_leverage", 1.0)) / 100.0, 1.0), 10.0)
        contest_equity_bands = [
            ContestEquityBand(10_000.0, 0.03, 6.0, "10k-12.5k"),
            ContestEquityBand(12_500.0, 0.04, 8.0, "12.5k-25k"),
            ContestEquityBand(25_000.0, 0.05, 10.0, "25k-50k"),
            ContestEquityBand(50_000.0, 0.06, 12.0, "50k-100k"),
            ContestEquityBand(100_000.0, 0.07, 15.0, "100k+"),
        ]
        contest_drawdown_reduce_bands = [
            ContestThrottleBand(0.08, 0.50, reason="contest drawdown throttle: 50% size"),
            ContestThrottleBand(0.12, 0.25, max_new_positions=1, reason="contest drawdown throttle: 25% size, 1 new position max"),
            ContestThrottleBand(0.16, 0.0, max_new_positions=0, block_new_entries=True, reason="contest drawdown throttle: manage-only"),
            ContestThrottleBand(0.20, 0.0, max_new_positions=0, block_new_entries=True, force_flatten=True, reason="contest drawdown stop: flatten and stop"),
        ]
        contest_profit_lock_bands = [
            ContestProfitLockBand(0.05, 0.75, reason="contest profit lock: reduced size after +5%"),
            ContestProfitLockBand(0.10, 0.50, reason="contest profit lock: reduced size after +10%"),
            ContestProfitLockBand(0.15, 0.50, top_rank_only=True, reason="contest profit lock: top-ranked entries only after +15%"),
        ]
        contest_force_flat_time_utc = "20:45"
        contest_friday_force_flat_time_utc = "19:45"
        contest_intraday_only = True

    return RiskConfig(
        profile=profile,
        allow_live=settings.max_real_risk > 0,
        total_exposure_cap=total_exposure_cap,
        max_symbol_weight=max_symbol_weight,
        max_major_weight=settings.max_major_weight,
        max_positions=max_positions,
        drawdown_kill_switch_pct=drawdown_kill_switch_pct,
        daily_loss_limit_pct=daily_loss_limit_pct,
        execution_stale_after_seconds=settings.execution_stale_after_seconds,
        regime_stale_after_seconds=settings.regime_stale_after_seconds,
        stale_position_timeout_minutes=settings.stale_position_timeout_minutes,
        notional_multiplier=notional_multiplier,
        contest_active_symbol_cap=contest_active_symbol_cap,
        contest_equity_bands=contest_equity_bands,
        contest_drawdown_reduce_bands=contest_drawdown_reduce_bands,
        contest_profit_lock_bands=contest_profit_lock_bands,
        contest_force_flat_time_utc=contest_force_flat_time_utc,
        contest_friday_force_flat_time_utc=contest_friday_force_flat_time_utc,
        contest_intraday_only=contest_intraday_only,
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


def _sandbox_executor(settings: Settings, artifact_dir: Path | None = None) -> SandboxExecutor:
    return SandboxExecutor(
        wallet_address=settings.wallet_address,
        artifact_dir=artifact_dir or settings.artifact_dir,
        chain_id=settings.chain_id,
        risk_router_address=settings.risk_router_address,
        private_key=settings.private_key,
    )


def _build_pipeline() -> TradingPipeline:
    settings = _settings()
    return TradingPipeline(
        config=PipelineConfig(
            report_dir=settings.report_dir,
            artifact_dir=settings.artifact_dir,
            starting_cash=settings.starting_cash,
            profit_target=settings.profit_target,
        ),
        strategy_config=_strategy_config(settings),
        risk_config=_risk_config(settings),
        ledger=_default_ledger(),
        paper_broker=InMemoryPaperBroker(),
        sandbox_executor=_sandbox_executor(settings),
    )


def _mt5_symbols(settings: Settings) -> list[str]:
    configured = getattr(settings, "mt5_symbols", None)
    if configured:
        configured_map = {symbol.upper(): symbol for symbol in configured}
        core = [configured_map[symbol] for symbol in SAFE_MT5_SYMBOLS if symbol in configured_map]
        if core:
            return core
        return list(configured)
    return SAFE_MT5_SYMBOLS.copy()


def _mt5_client_from_settings(settings: Settings):
    from skadooch.data.mt5 import MT5Client

    return MT5Client(
        login=settings.mt5_login,
        password=settings.mt5_password,
        server=settings.mt5_server,
    )


def _mt5_preflight_payload(settings: Settings) -> dict[str, Any]:
    client = _mt5_client_from_settings(settings)
    return client.preflight(_mt5_symbols(settings))


def _mt5_status_payload(settings: Settings) -> dict[str, Any]:
    from skadooch.execution.mt5 import MT5Executor

    client = _mt5_client_from_settings(settings)
    return MT5Executor(client=client, mode="mt5-paper").get_portfolio_status()


def _contest_status_fields(contest_state: dict[str, Any]) -> dict[str, Any]:
    milestone_reached = bool(contest_state.get("milestone_reached", False))
    ratchet_stage = str(contest_state.get("ratchet_stage", "bootstrap") or "bootstrap")
    if ratchet_stage == "manage_only":
        milestone_status = "manage_only"
    else:
        milestone_status = "reached" if milestone_reached else "pending"
    return {
        "closed_pnl_total": round(float(contest_state.get("closed_pnl_total", 0.0) or 0.0), 2),
        "profitable_closes": int(contest_state.get("profitable_closes", 0) or 0),
        "loss_closes": int(contest_state.get("loss_closes", 0) or 0),
        "last_closed_profit": round(float(contest_state.get("last_closed_profit", 0.0) or 0.0), 2),
        "milestone_reached": milestone_reached,
        "milestone_status": milestone_status,
        "ratchet_stage": ratchet_stage,
        "broker_ledger_divergence": bool(contest_state.get("broker_ledger_divergence", False)),
    }


def _setup_logging(verbose: bool = False, log_file: Path | None = None) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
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


@app.command("run")
def run_agent(
    mode: str = typer.Option(None, help="Trading mode: paper, live, or sandbox"),
    interval: int = typer.Option(60, help="Cycle interval in seconds"),
    pairs: str | None = typer.Option(None, help="Comma-separated trading pairs (MT5 standard or Kraken)"),
    cash: float | None = typer.Option(None, help="Starting cash for paper trading"),
    target: float | None = typer.Option(None, help="Profit target in USD for the goal tracker"),
    use_kraken_paper: bool = typer.Option(True, help="Use Kraken CLI paper trading (recommended)"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
    log_file: Path | None = typer.Option(None, help="Path to log file"),
):
    """Start the autonomous trading agent."""
    _setup_logging(verbose, log_file)

    settings = _settings()
    if mode is None:
        if str(settings.mode).startswith("mt5"):
            mode = settings.mode
        elif settings.mt5_login and settings.mt5_server:
            mode = "mt5-paper"
        else:
            mode = settings.mode
    if cash is None:
        cash = settings.starting_cash
    if pairs:
        symbols = [pair.strip() for pair in pairs.split(",") if pair.strip()]
    elif str(mode).startswith("mt5"):
        symbols = _mt5_symbols(settings)
    else:
        symbols = [pair.strip() for pair in "BTCUSD,ETHUSD,SOLUSD,XRPUSD".split(",") if pair.strip()]

    # Get OpenRouter API key from environment
    import os
    openrouter_key = os.getenv("OPENROUTER_API_KEY") or os.getenv("SKADOOCH_OPENROUTER_API_KEY")

    scheduler = AutonomousScheduler(
        config=SchedulerConfig(
            mode=mode,
            cycle_interval_seconds=interval,
            symbols=symbols,
            starting_cash=cash,
            profit_target=target if target is not None else settings.profit_target,
            artifact_dir=settings.artifact_dir,
            report_dir=settings.report_dir,
            regime_interval_minutes=settings.regime_interval_minutes,
            execution_interval_minutes=settings.execution_interval_minutes,
            regime_window_size=settings.regime_window_size,
            execution_window_size=settings.execution_window_size,
            use_kraken_paper=use_kraken_paper,
            openrouter_api_key=openrouter_key,
            mt5_login=settings.mt5_login,
            mt5_password=settings.mt5_password,
            mt5_server=settings.mt5_server,
            news_api_key=settings.news_api_key,
        ),
        strategy_config=_strategy_config(settings, mode_override=mode),
        risk_config=_risk_config(settings, mode_override=mode),
        kraken_client=_kraken_client(settings),
        ledger=_default_ledger(),
        sandbox_executor=_sandbox_executor(settings) if mode == "sandbox" else None,
        prism_client=_prism_client(settings),
    )
    scheduler.run()


@app.command("status")
def show_status():
    """Show current portfolio status and recent performance."""
    state = _default_ledger().load_portfolio_state()
    if state is None:
        typer.echo(json.dumps({"status": "no portfolio state found - run 'skadooch run' first"}))
        return
    typer.echo(json.dumps(state, indent=2))


@app.command("backtest")
def backtest(
    market: list[str] = typer.Option(None, help="Repeatable SYMBOL=path market spec."),
    csv: Path | None = typer.Option(None, exists=True),
    symbol: str = typer.Option("BTCUSD"),
    initial_cash: float = 10_000.0,
):
    """Run a historical backtest."""
    snapshots = _load_market_input(market, csv, symbol)
    settings = _settings()
    engine = BacktestEngine(_strategy_config(settings), _risk_config(settings))
    result = engine.run(snapshots=snapshots, initial_cash=initial_cash)
    typer.echo(json.dumps(to_dict(result)))


@app.command("auto-tune")
def auto_tune(
    market: list[str] = typer.Option(None, help="Repeatable SYMBOL=path market spec."),
    csv: Path | None = typer.Option(None, exists=True),
    symbol: str = typer.Option("BTCUSD"),
    initial_cash: float = 10_000.0,
):
    """Run walk-forward optimization to find best parameters."""
    snapshots = _load_market_input(market, csv, symbol)
    typer.echo("Starting Auto-Tuning Optimizer over historical data...")
    best_strat, best_risk = run_optimizer(historical_snapshots=snapshots, initial_cash=initial_cash)
    typer.echo(f"Optimal Strategy Config: {best_strat}")
    typer.echo(f"Optimal Risk Config: {best_risk}")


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


@app.command("report-daily")
def report_daily():
    """Generate report payloads."""
    settings = _settings()
    ledger = _default_ledger()
    report = ReportBuilder(ledger=ledger, report_dir=settings.report_dir).build(mode=settings.mode)
    typer.echo(json.dumps(to_dict(report)))


@app.command("sync-reputation")
def sync_reputation():
    """Generate reputation sync payload for ERC-8004."""
    settings = _settings()
    ledger = _default_ledger()
    report = ReportBuilder(ledger=ledger, report_dir=settings.report_dir).build(mode=settings.mode)
    payload = {
        "agent_id": settings.agent_name,
        "pnl": report.total_realized_pnl + report.total_unrealized_pnl,
        "drawdown": report.max_drawdown,
        "validation_score": report.validation_score,
        "validation_count": len(report.artifacts),
        "status": "pending-chain-config",
    }
    typer.echo(json.dumps(payload))


@app.command("agent-identity")
def agent_identity():
    """Generate the Agent Registration JSON required for the ERC-8004 Registry (e.g. surge.xyz)."""
    settings = _settings()
    payload = {
        "name": settings.agent_name,
        "description": "Autonomous AI Trading Agent competing in the LabLab.ai Hackathon. Skadooch utilizes multi-regime anomaly detection, profit-lock ratcheting, and PRISM-powered NLP sentiment inference for superior risk-adjusted returns within the Hackathon Capital Sandbox.",
        "image": "ipfs://QmYourImageHashHere", # User to replace with actual IPFS hash of the generated avatar
        "properties": {
            "version": "2.0.0",
            "capabilities": ["trading", "risk_management", "on_chain_validation", "fee_aware_optimization", "sentiment_inference"],
            "endpoints": {
                "dashboard": "http://localhost:8000"
            },
            "agent_wallet": settings.wallet_address,
            "social_handle": settings.social_handle
        }
    }
    typer.echo(json.dumps(payload, indent=2))
    typer.echo("\n---")
    typer.echo("UPLOAD INSTRUCTIONS:")
    typer.echo("1. Upload the 'skadooch_agent_avatar.png' image to an IPFS provider (like Pinata or nft.storage).")
    typer.echo("2. Replace 'ipfs://QmYourImageHashHere' above with your actual IPFS hash.")
    typer.echo("3. Submit this final JSON to the ERC-8004 identity registry (e.g., via surge.xyz or base block explorer).")


@app.command("social-post")
def social_post(post_type: str = typer.Option("performance", help="Post type: performance, engineering, daily")):
    """Generate a Twitter/X post for social engagement scoring."""
    settings = _settings()
    ledger = _default_ledger()
    report = ReportBuilder(ledger=ledger, report_dir=settings.report_dir).build(mode=settings.mode)
    key_map = {
        "performance": "twitter_performance",
        "engineering": "twitter_engineering",
        "daily": "twitter_daily",
    }
    post_key = key_map.get(post_type, "twitter_performance")
    post = report.social_posts.get(post_key, report.social_post)
    typer.echo("\n" + "=" * 50)
    typer.echo("📋 COPY & POST TO TWITTER/X:")
    typer.echo("=" * 50)
    typer.echo(post)
    typer.echo("=" * 50 + "\n")


@app.command("export-competition")
def export_competition():
    """Export full competition submission data package."""
    settings = _settings()
    ledger = _default_ledger()
    report = ReportBuilder(ledger=ledger, report_dir=settings.report_dir).build(mode=settings.mode)
    export = {
        "agent_name": settings.agent_name,
        "wallet_address": settings.wallet_address,
        "social_handle": settings.social_handle,
        "mode": settings.mode,
        "performance": {
            "total_realized_pnl": report.total_realized_pnl,
            "total_unrealized_pnl": report.total_unrealized_pnl,
            "win_rate": report.win_rate,
            "profit_factor": report.profit_factor,
            "sharpe_ratio": report.sharpe_ratio,
            "sortino_ratio": report.sortino_ratio,
            "calmar_ratio": report.calmar_ratio,
            "max_drawdown": report.max_drawdown,
            "trade_count": report.trade_count,
            "expectancy": report.expectancy,
        },
        "validation": {
            "score": report.validation_score,
            "artifact_count": len(report.artifacts),
        },
        "social_engagement_score": report.social_engagement_score,
        "symbol_attribution": report.symbol_attribution,
        "active_regimes": report.active_regimes,
        "timestamp": json.dumps(None),
    }
    output_path = settings.report_dir / "competition-export.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(export, indent=2), encoding="utf-8")
    typer.echo(json.dumps(export, indent=2))
    typer.echo(f"\n✅ Exported to {output_path}")


@app.command("serve-api")
def serve_api(host: str = "127.0.0.1", port: int = 8000):
    """Start the FastAPI dashboard server."""
    import uvicorn

    uvicorn.run(create_app(), host=host, port=port)


@app.command("test-kraken")
def test_kraken():
    """Test Kraken CLI connectivity."""
    _setup_logging(verbose=True)
    settings = _settings()
    client = _kraken_client(settings)
    try:
        status = client.status()
        typer.echo(f"OK Kraken CLI status: {json.dumps(status)}")
    except Exception as exc:  # pragma: no cover - connectivity path
        typer.echo(f"ERROR Kraken CLI error: {exc}")
        raise typer.Exit(1) from exc

    try:
        ticker = client.ticker("BTCUSD")
        typer.echo(f"OK BTC ticker: {json.dumps(ticker)}")
    except Exception as exc:  # pragma: no cover - connectivity path
        typer.echo(f"ERROR Ticker error: {exc}")


@app.command("test-mt5")
def test_mt5():
    """Test MetaTrader 5 connectivity and basic symbol fetching."""
    _setup_logging(verbose=True)
    payload = _mt5_preflight_payload(_settings())
    typer.echo(json.dumps(payload))
    if not payload.get("can_trade", False):
        raise typer.Exit(1)
    return
    settings = _settings()
    
    from skadooch.data.mt5 import MT5Client, MT5Error
    
    client = MT5Client(
        login=settings.mt5_login,
        password=settings.mt5_password,
        server=settings.mt5_server,
    )
    
    typer.echo("Initializing MT5 Connection...")
    try:
        if client.initialize():
            typer.echo("✅ MT5 explicitly connected.")
            account = client.account_info()
            typer.echo(f"✅ Account Info: {account.login} / Balance: {account.balance}")
            
            typer.echo("Fetching EURUSD Quote...")
            tick = client.symbol_info_tick("EURUSD")
            typer.echo(f"✅ EURUSD Quote: Bid={tick.bid} Ask={tick.ask}")
            
            typer.echo("Fetching XTIUSD (Oil) Quote...")
            tick = client.symbol_info_tick("XTIUSD")
            typer.echo(f"✅ XTIUSD Quote: Bid={tick.bid} Ask={tick.ask}")
        else:
            typer.echo("❌ MT5 failed to connect.")
    except Exception as exc:
        typer.echo(f"❌ MT5 Exception occurred: {exc}")
        raise typer.Exit(1) from exc

@app.command("mt5-preflight")
def mt5_preflight():
    """Show MT5 terminal, account, and symbol readiness as JSON."""
    _setup_logging(verbose=True)
    payload = _mt5_preflight_payload(_settings())
    typer.echo(json.dumps(payload))
    if not payload.get("can_trade", False):
        raise typer.Exit(1)


@app.command("mt5-status")
def mt5_status():
    """Show MT5 broker balance, equity, and open-position state as JSON."""
    _setup_logging(verbose=True)
    settings = _settings()
    payload = _mt5_status_payload(settings)
    state = _default_ledger().load_portfolio_state() or {}
    contest_state = state.get("contest_state", {})
    payload["contest_state"] = contest_state
    payload.update(_contest_status_fields(contest_state))
    typer.echo(json.dumps(payload))


@app.command("mt5-reset-session")
def mt5_reset_session():
    """Archive the current ledger and seed a clean MT5 contest session."""
    _setup_logging(verbose=True)
    settings = _settings()
    payload = _mt5_preflight_payload(settings)
    if not payload.get("connected", False):
        typer.echo(json.dumps(payload))
        raise typer.Exit(1)

    broker_status = _mt5_status_payload(settings)
    archived = reset_mt5_session(
        ledger=_default_ledger(),
        config=PipelineConfig(
            report_dir=settings.report_dir,
            artifact_dir=settings.artifact_dir,
            starting_cash=settings.starting_cash,
            profit_target=settings.profit_target,
        ),
        broker_status=broker_status,
        archive_dir=settings.artifact_dir / "archives",
    )
    typer.echo(
        json.dumps(
            {
                "ok": True,
                "archived_ledger": str(archived),
                "balance": broker_status.get("balance", settings.starting_cash),
                "equity": broker_status.get("equity", settings.starting_cash),
            }
        )
    )


if __name__ == "__main__":
    app()
