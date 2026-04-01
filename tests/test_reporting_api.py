from __future__ import annotations

from fastapi.testclient import TestClient

from skadooch.ledger.store import LedgerStore
from skadooch.pipeline import PipelineConfig, TradingPipeline
from skadooch.reporting.daily import ReportBuilder
from skadooch.risk.engine import RiskConfig
from skadooch.service import create_app
from skadooch.strategy.engine import StrategyConfig
from skadooch.execution.paper import InMemoryPaperBroker
from skadooch.execution.sandbox import SandboxExecutor


def test_reporting_and_api_surface_basket_status_and_attribution(bullish_basket_snapshots, temp_paths):
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    pipeline = TradingPipeline(
        config=PipelineConfig(report_dir=temp_paths["report_dir"]),
        strategy_config=StrategyConfig(),
        risk_config=RiskConfig(max_position_notional=2_000, total_exposure_cap=0.60, max_positions=3),
        ledger=ledger,
        paper_broker=InMemoryPaperBroker(),
        sandbox_executor=SandboxExecutor(
            wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
            artifact_dir=temp_paths["artifact_dir"],
            chain_id=84532,
            risk_router_address="0x0000000000000000000000000000000000000001",
        ),
    )
    pipeline.run_sandbox_cycle(bullish_basket_snapshots)
    report = ReportBuilder(ledger=ledger, report_dir=temp_paths["report_dir"]).build(mode="sandbox")

    app = create_app(
        ledger=ledger,
        report_dir=temp_paths["report_dir"],
        agent_name="Skadooch",
        wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
        social_handle="@bryan_llc14224",
    )
    client = TestClient(app)

    health = client.get("/health")
    status = client.get("/status")
    agent = client.get("/agent.json")
    metrics = client.get("/api/metrics")
    signals = client.get("/api/signals")
    runtime = client.get("/api/runtime")
    positions = client.get("/api/positions")
    latest_report = client.get("/reports/latest")
    latest_artifact = ledger.latest_artifact()
    if latest_artifact is not None:
        artifact = client.get(f"/artifacts/{latest_artifact.artifact_id}")
    else:
        artifact = None

    assert health.status_code == 200
    assert health.json()["ok"] is True
    assert status.json()["latest_mode"] == "sandbox"
    assert status.json()["kill_switch_active"] is False
    assert set(status.json()["regimes"]) == {"BTCUSD", "ETHUSD", "SOLUSD"}
    assert "runtime_health" in status.json()
    assert "open_positions" in status.json()
    assert "ranked_signals" in status.json()
    assert "latest_artifacts" in status.json()
    assert "portfolio_risk" in status.json()
    assert agent.json()["wallet_address"].startswith("0x")
    assert metrics.status_code == 200
    assert "fees_paid" in metrics.json()
    assert "slippage_paid" in metrics.json()
    assert "expectancy" in metrics.json()
    assert signals.status_code == 200
    assert runtime.status_code == 200
    assert "runtime_health" in runtime.json()
    assert positions.status_code == 200
    assert latest_report.json()["date"] == report.date
    assert "symbol_attribution" in latest_report.json()
    assert "portfolio_risk" in latest_report.json()
    assert "active_regimes" in latest_report.json()
    if artifact is not None:
        assert artifact.status_code == 200
        assert artifact.json()["artifact_type"] == "validation"


def test_api_surfaces_goal_tracking_and_latest_reports(dual_timeframe_market, temp_paths):
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    pipeline = TradingPipeline(
        config=PipelineConfig(
            report_dir=temp_paths["report_dir"],
            artifact_dir=temp_paths["artifact_dir"],
            starting_cash=50_000,
            profit_target=1_000.0,
        ),
        strategy_config=StrategyConfig(),
        risk_config=RiskConfig(max_position_notional=11_000, total_exposure_cap=0.60, max_positions=3),
        ledger=ledger,
        paper_broker=InMemoryPaperBroker(),
        sandbox_executor=SandboxExecutor(
            wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
            artifact_dir=temp_paths["artifact_dir"],
            chain_id=84532,
            risk_router_address="0x0000000000000000000000000000000000000001",
        ),
    )
    pipeline.run_paper_cycle(dual_timeframe_market)
    ReportBuilder(ledger=ledger, report_dir=temp_paths["report_dir"]).build(mode="paper")

    app = create_app(
        ledger=ledger,
        report_dir=temp_paths["report_dir"],
        agent_name="Skadooch",
        wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
        social_handle="@bryan_llc14224",
    )
    client = TestClient(app)

    status = client.get("/status")
    metrics = client.get("/api/metrics")
    latest_report = client.get("/api/reports/latest")

    assert status.status_code == 200
    assert status.json()["goal_equity"] == 51_000.0
    assert "remaining_to_goal" in status.json()
    assert "elapsed_seconds" in status.json()
    assert metrics.json()["pace_per_hour"] is not None
    assert latest_report.status_code == 200
    assert "daily" in latest_report.json()
    assert "intraday" in latest_report.json()


def test_dashboard_endpoint_aggregates_ui_payload(dual_timeframe_market, temp_paths):
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    pipeline = TradingPipeline(
        config=PipelineConfig(
            report_dir=temp_paths["report_dir"],
            artifact_dir=temp_paths["artifact_dir"],
            starting_cash=50_000,
            profit_target=1_000.0,
        ),
        strategy_config=StrategyConfig(),
        risk_config=RiskConfig(max_position_notional=11_000, total_exposure_cap=0.60, max_positions=3),
        ledger=ledger,
        paper_broker=InMemoryPaperBroker(),
        sandbox_executor=SandboxExecutor(
            wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
            artifact_dir=temp_paths["artifact_dir"],
            chain_id=84532,
            risk_router_address="0x0000000000000000000000000000000000000001",
        ),
    )
    pipeline.run_paper_cycle(dual_timeframe_market)
    ReportBuilder(ledger=ledger, report_dir=temp_paths["report_dir"]).build(mode="paper")

    app = create_app(
        ledger=ledger,
        report_dir=temp_paths["report_dir"],
        agent_name="Skadooch",
        wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
        social_handle="@bryan_llc14224",
    )
    client = TestClient(app)

    dashboard = client.get("/api/dashboard")

    assert dashboard.status_code == 200
    payload = dashboard.json()
    assert "runtime" in payload
    assert "performance" in payload
    assert "goal_progress" in payload
    assert "open_positions" in payload
    assert "executions" in payload
    assert "active_signals" in payload
    assert "risk_state" in payload
    assert "active_regimes" in payload
    assert "equity_curve" in payload
    assert "reports" in payload
    assert "learning" in payload

    assert payload["goal_progress"]["starting_cash"] == 50_000
    assert payload["goal_progress"]["goal_equity"] == 51_000.0
    assert "remaining_to_goal" in payload["goal_progress"]
    assert "elapsed_seconds" in payload["goal_progress"]

    performance = payload["performance"]
    assert "equity" in performance
    assert "realized_pnl" in performance
    assert "unrealized_pnl" in performance
    assert "exposure_pct" in performance
    assert "win_rate" in performance
    assert "expectancy" in performance
    assert "pace_per_hour" in performance
    assert "max_drawdown_pct" in performance
    assert "sharpe_ratio" in performance
    assert "social_engagement_score" in performance
    assert "fees_paid" in performance
    assert "slippage_paid" in performance
    assert "trade_count" in performance

    assert isinstance(payload["executions"], list)
    assert len(payload["executions"]) <= 50
    assert isinstance(payload["equity_curve"], list)
    assert "global_win_rate" in payload["learning"]
