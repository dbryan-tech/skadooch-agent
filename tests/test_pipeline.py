from __future__ import annotations

from pathlib import Path

from skadooch.execution.paper import InMemoryPaperBroker
from skadooch.execution.sandbox import SandboxExecutor
from skadooch.ledger.store import LedgerStore
from skadooch.pipeline import BacktestEngine, PipelineConfig, TradingPipeline
from skadooch.risk.engine import RiskConfig
from skadooch.strategy.engine import StrategyConfig


def test_backtest_engine_returns_symbol_attribution_and_risk_metrics(bullish_basket_snapshots):
    engine = BacktestEngine(
        strategy_config=StrategyConfig(),
        risk_config=RiskConfig(max_position_notional=2_000, total_exposure_cap=0.72),
    )

    result = engine.run(bullish_basket_snapshots, initial_cash=10_000)

    assert result.trade_count >= 1
    assert result.final_equity >= 10_000
    assert len(result.equity_curve) == len(next(iter(bullish_basket_snapshots.values())))
    assert result.max_drawdown >= 0
    assert set(result.symbol_attribution) == {"BTCUSD", "ETHUSD", "SOLUSD"}
    assert result.risk_summary["kill_switch_triggers"] == 0


def test_sandbox_cycle_emits_validation_bundles_for_each_target(bullish_basket_snapshots, temp_paths):
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    pipeline = TradingPipeline(
        config=PipelineConfig(),
        strategy_config=StrategyConfig(),
        risk_config=RiskConfig(max_position_notional=2_000, total_exposure_cap=0.72),
        ledger=ledger,
        paper_broker=InMemoryPaperBroker(),
        sandbox_executor=SandboxExecutor(
            wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
            artifact_dir=temp_paths["artifact_dir"],
            chain_id=84532,
            risk_router_address="0x0000000000000000000000000000000000000001",
        ),
    )

    result = pipeline.run_sandbox_cycle(bullish_basket_snapshots)
    artifact = ledger.latest_artifact()
    cycle = ledger.latest_cycle()

    assert result.mode == "sandbox"
    assert result.risk_state.kill_switch_active is False
    assert len(result.targets) >= 1
    assert len(result.validation_bundles) == len(result.targets)
    assert artifact is not None
    assert artifact.artifact_type == "validation"
    assert Path(artifact.path).exists()
    assert cycle is not None
    assert cycle["regimes"]["BTCUSD"] == "bullish"
    assert artifact.payload["validation_bundle"]["portfolio_target"]["symbol"] in {"BTCUSD", "ETHUSD", "SOLUSD"}


def test_paper_cycle_persists_portfolio_state_between_cycles(bullish_basket_snapshots, temp_paths):
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    pipeline = TradingPipeline(
        config=PipelineConfig(),
        strategy_config=StrategyConfig(),
        risk_config=RiskConfig(max_position_notional=2_000, total_exposure_cap=0.72),
        ledger=ledger,
        paper_broker=InMemoryPaperBroker(),
        sandbox_executor=SandboxExecutor(
            wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
            artifact_dir=temp_paths["artifact_dir"],
            chain_id=84532,
            risk_router_address="0x0000000000000000000000000000000000000001",
        ),
    )

    first_cycle = pipeline.run_paper_cycle(bullish_basket_snapshots)
    first_state = ledger.load_portfolio_state()
    second_cycle = pipeline.run_paper_cycle(bullish_basket_snapshots)
    second_state = ledger.load_portfolio_state()

    assert first_cycle.executions
    assert first_state is not None
    assert second_state is not None
    assert second_state["cash"] < 10_000
    assert second_state["positions"]["BTCUSD"] < first_state["positions"]["BTCUSD"] * 1.2
    assert len(second_cycle.executions) < len(first_cycle.executions)


def test_paper_cycle_exits_positions_on_bearish_reversal(
    bullish_basket_snapshots,
    bearish_basket_snapshots,
    temp_paths,
):
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    pipeline = TradingPipeline(
        config=PipelineConfig(),
        strategy_config=StrategyConfig(),
        risk_config=RiskConfig(max_position_notional=2_000, total_exposure_cap=0.72),
        ledger=ledger,
        paper_broker=InMemoryPaperBroker(),
        sandbox_executor=SandboxExecutor(
            wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
            artifact_dir=temp_paths["artifact_dir"],
            chain_id=84532,
            risk_router_address="0x0000000000000000000000000000000000000001",
        ),
    )

    pipeline.run_paper_cycle(bullish_basket_snapshots)
    reversal_cycle = pipeline.run_paper_cycle(bearish_basket_snapshots)
    state = ledger.load_portfolio_state()

    assert any(execution.side == "sell" for execution in reversal_cycle.executions)
    assert state is not None
    assert all(quantity == 0 for quantity in state["positions"].values())
