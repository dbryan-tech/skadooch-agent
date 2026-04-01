from __future__ import annotations

from datetime import UTC, datetime

import pytest

from skadooch.execution.live import KrakenLiveExecutor
from skadooch.execution.paper import InMemoryPaperBroker
from skadooch.execution.sandbox import SandboxExecutor
from skadooch.ledger.store import LedgerStore
from skadooch.pipeline import PipelineConfig, TradingPipeline
from skadooch.risk.engine import RiskConfig
from skadooch.scheduler import AutonomousScheduler, SchedulerConfig
from skadooch.schemas.models import CycleResult, MarketSnapshot, PortfolioRiskState, RuntimeStatus
from skadooch.strategy.engine import StrategyConfig


class StubKrakenClient:
    def __init__(self, portfolio_status: dict | None = None) -> None:
        self.portfolio_status = portfolio_status or {}
        self.paper_orders: list[tuple[str, float, str, float | None]] = []
        self.live_orders: list[tuple[str, float, str, float | None]] = []
        self.dead_man_refreshes = 0

    def paper_init(self, balance: float = 10_000, currency: str = "USD") -> dict:
        return {"balance": balance, "currency": currency}

    def paper_buy(self, symbol: str, volume: float, order_type: str = "market", price: float | None = None) -> dict:
        self.paper_orders.append((symbol, volume, order_type, price))
        return {"txid": "paper-order-1", "fills": [{"price": "100.4"}]}

    def paper_sell(self, symbol: str, volume: float, order_type: str = "market", price: float | None = None) -> dict:
        self.paper_orders.append((symbol, volume, order_type, price))
        return {"txid": "paper-order-2", "fills": [{"price": "99.6"}]}

    def order_buy(self, symbol: str, volume: float, order_type: str = "market", price: float | None = None) -> dict:
        self.live_orders.append((symbol, volume, order_type, price))
        return {"txid": "live-order-1"}

    def order_sell(self, symbol: str, volume: float, order_type: str = "market", price: float | None = None) -> dict:
        self.live_orders.append((symbol, volume, order_type, price))
        return {"txid": "live-order-2"}

    def paper_balance(self) -> dict:
        return self.portfolio_status

    def balance(self) -> dict:
        return self.portfolio_status

    def paper_orders(self) -> dict:
        return {"open": []}

    def open_orders(self) -> dict:
        return {"open": []}

    def cancel_after(self, seconds: int = 120) -> dict:
        self.dead_man_refreshes += 1
        return {"triggered": seconds}


def _build_scheduler(temp_paths, *, mode: str, portfolio_status: dict | None = None) -> AutonomousScheduler:
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    return AutonomousScheduler(
        config=SchedulerConfig(mode=mode, symbols=["BTCUSD", "ETHUSD", "SOLUSD"], use_kraken_paper=True),
        strategy_config=StrategyConfig(),
        risk_config=RiskConfig(max_position_notional=2_000, total_exposure_cap=0.60, max_positions=3),
        kraken_client=StubKrakenClient(portfolio_status=portfolio_status),
        ledger=ledger,
        sandbox_executor=SandboxExecutor(
            wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
            artifact_dir=temp_paths["artifact_dir"],
            chain_id=84532,
            risk_router_address="0x0000000000000000000000000000000000000001",
        ),
    )


@pytest.mark.parametrize("mode", ["paper", "live"])
def test_scheduler_uses_kraken_executor_as_pipeline_broker(temp_paths, mode):
    scheduler = _build_scheduler(temp_paths, mode=mode)

    assert scheduler.pipeline.paper_broker is scheduler.kraken_executor
    assert scheduler.kraken_executor.mode == mode


def test_live_executor_uses_reported_fill_price_when_available():
    client = StubKrakenClient()
    executor = KrakenLiveExecutor(client=client, mode="paper", fee_rate=0.0018)
    market = MarketSnapshot(
        symbol="BTCUSD",
        timestamp=datetime(2026, 3, 30, 10, 0, tzinfo=UTC),
        price=100.0,
        volume=10_000.0,
        bid=99.9,
        ask=100.1,
        source="fixture",
        interval_minutes=5,
        open=99.8,
        high=100.4,
        low=99.7,
    )

    execution = executor.execute("buy", "BTCUSD", 1.0, market)

    assert execution.accepted is True
    assert execution.fill_price == 100.4
    assert execution.slippage_paid == 0.3
    assert execution.reference == "paper-order-1"


def test_live_executor_falls_back_to_market_when_limit_order_stays_open():
    class OpenOrderClient(StubKrakenClient):
        def __init__(self) -> None:
            super().__init__()
            self.order_checks = 0

        def paper_buy(self, symbol, volume, order_type="market", price=None):
            self.paper_orders.append((symbol, volume, order_type, price))
            if order_type == "limit":
                return {"order_id": "limit-order-1"}
            return {"txid": "paper-order-3", "fills": [{"price": "100.7"}]}

        def paper_orders(self) -> dict:
            self.order_checks += 1
            return {"open": [{"order_id": "limit-order-1"}]}

    client = OpenOrderClient()
    executor = KrakenLiveExecutor(
        client=client,
        mode="paper",
        fee_rate=0.0,
        limit_wait_seconds=0.0,
        poll_interval_seconds=0.0,
        twap_notional_threshold=10_000,
    )
    market = MarketSnapshot(
        symbol="BTCUSD",
        timestamp=datetime(2026, 3, 30, 10, 0, tzinfo=UTC),
        price=100.0,
        volume=10_000.0,
        bid=99.9,
        ask=100.1,
        source="fixture",
        interval_minutes=5,
        open=99.8,
        high=100.4,
        low=99.7,
    )

    execution = executor.execute("buy", "BTCUSD", 1.0, market)

    assert execution.accepted is True
    assert [order[2] for order in client.paper_orders] == ["limit", "market"]
    assert execution.fill_price == 100.7


def test_live_executor_splits_large_orders_into_twap_slices():
    client = StubKrakenClient()
    executor = KrakenLiveExecutor(
        client=client,
        mode="paper",
        fee_rate=0.0,
        limit_wait_seconds=0.0,
        poll_interval_seconds=0.0,
        twap_notional_threshold=200.0,
        twap_slices=3,
        twap_duration_seconds=0.0,
    )
    market = MarketSnapshot(
        symbol="BTCUSD",
        timestamp=datetime(2026, 3, 30, 10, 0, tzinfo=UTC),
        price=100.0,
        volume=10_000.0,
        bid=99.9,
        ask=100.1,
        source="fixture",
        interval_minutes=5,
        open=99.8,
        high=100.4,
        low=99.7,
    )

    execution = executor.execute("buy", "BTCUSD", 6.0, market)

    assert execution.accepted is True
    assert len(client.paper_orders) == 3
    assert round(sum(order[1] for order in client.paper_orders), 6) == 6.0


def test_pipeline_syncs_broker_balances_into_portfolio_state(dual_timeframe_market, temp_paths):
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    pipeline = TradingPipeline(
        config=PipelineConfig(starting_cash=10_000, profit_target=5_000),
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

    state = pipeline.sync_broker_state(
        {
            "balances": {
                "ZUSD": "1250.5",
                "XXBT": "0.1",
                "XETH": "2.0",
                "SOL": "3.0",
            }
        },
        dual_timeframe_market,
    )
    stored = ledger.load_portfolio_state()

    assert state.cash == 1250.5
    assert state.positions == {"BTCUSD": 0.1, "ETHUSD": 2.0, "SOLUSD": 3.0}
    assert stored is not None
    assert stored["positions"] == {"BTCUSD": 0.1, "ETHUSD": 2.0, "SOLUSD": 3.0}
    assert stored["cash"] == 1250.5


def test_scheduler_runs_live_cycles_and_refreshes_dead_man_switch(monkeypatch, dual_timeframe_market, temp_paths):
    scheduler = _build_scheduler(temp_paths, mode="live")
    scheduler.feed = type("StubFeed", (), {"fetch_all": lambda self: dual_timeframe_market})()

    cycle = CycleResult(
        cycle_id="cycle-test",
        mode="live",
        timestamp=datetime.now(UTC),
        risk_state=PortfolioRiskState(
            approved=False,
            kill_switch_active=False,
            cooldown_active=False,
            daily_loss_stop=False,
            drawdown=0.0,
            total_target_weight=0.0,
            total_target_notional=0.0,
            live_allowed=True,
            reasons=[],
        ),
        regimes={},
        runtime=RuntimeStatus(runtime_health="healthy"),
        equity=50_000.0,
        total_pnl=0.0,
        goal={"remaining_to_goal": 0.0},
    )

    run_live_called = {"count": 0}

    def fake_run_live_cycle(self, market, sentiment_data=None):
        run_live_called["count"] += 1
        return cycle

    monkeypatch.setattr(type(scheduler.pipeline), "run_live_cycle", fake_run_live_cycle)

    scheduler._run_cycle()

    assert run_live_called["count"] == 1
    assert scheduler.kraken_client.dead_man_refreshes == 1
