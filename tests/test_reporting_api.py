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
    latest_report = client.get("/reports/latest")
    artifact = client.get(f"/artifacts/{ledger.latest_artifact().artifact_id}")

    assert health.json() == {"ok": True}
    assert status.json()["latest_mode"] == "sandbox"
    assert status.json()["kill_switch_active"] is False
    assert set(status.json()["regimes"]) == {"BTCUSD", "ETHUSD", "SOLUSD"}
    assert status.json()["active_targets"]
    assert "portfolio_risk" in status.json()
    assert agent.json()["wallet_address"].startswith("0x")
    assert latest_report.json()["date"] == report.date
    assert "symbol_attribution" in latest_report.json()
    assert "portfolio_risk" in latest_report.json()
    assert "active_regimes" in latest_report.json()
    assert artifact.status_code == 200
    assert artifact.json()["artifact_type"] == "validation"
