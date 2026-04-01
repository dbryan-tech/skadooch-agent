from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from skadooch.cli import app, _mt5_symbols, _risk_config, _strategy_config
from skadooch.data.news import NewsFetcher
from skadooch.execution.mt5 import MT5Executor
from skadooch.execution.sandbox import SandboxExecutor
from skadooch.ledger.store import LedgerStore
from skadooch.pipeline import PipelineConfig, TradingPipeline, reset_mt5_session
from skadooch.risk.engine import RiskConfig
from skadooch.schemas.models import AlphaSignal, ExecutionResult, FeatureVector, MarketSnapshot, RegimeState, StrategyOutput
from skadooch.scheduler import AutonomousScheduler, SchedulerConfig
from skadooch.service import create_app
from skadooch.strategy.engine import StrategyConfig, StrategyEngine
from fastapi.testclient import TestClient
from skadooch.risk.engine import PortfolioState


class _FakeMT5Client:
    def initialize(self) -> bool:
        return True


class _FakeMt5Module:
    TRADE_ACTION_DEAL = 1
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2
    ORDER_FILLING_BOC = 3
    TRADE_RETCODE_DONE = 10009
    POSITION_TYPE_BUY = 0
    POSITION_TYPE_SELL = 1
    SYMBOL_TRADE_MODE_DISABLED = 0
    SYMBOL_TRADE_MODE_LONGONLY = 1
    SYMBOL_TRADE_MODE_SHORTONLY = 2
    SYMBOL_TRADE_MODE_CLOSEONLY = 3
    SYMBOL_TRADE_MODE_FULL = 4
    ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 2

    def __init__(self) -> None:
        self.sent_requests: list[dict] = []
        self._positions: dict[str, list[SimpleNamespace]] = {}
        self._symbols: dict[str, SimpleNamespace] = {}
        self._terminal = SimpleNamespace(
            tradeapi_disabled=False,
            trade_allowed=True,
            connected=True,
            dlls_allowed=False,
        )
        self._account = SimpleNamespace(
            login=4467762,
            leverage=1000,
            margin_mode=self.ACCOUNT_MARGIN_MODE_RETAIL_HEDGING,
            trade_allowed=True,
            trade_expert=True,
            server="Headway-Demo",
        )

    def initialize(self, path: str | None = None) -> bool:
        return True

    def login(self, login: int, password: str | None = None, server: str | None = None) -> bool:
        return login == self._account.login and server == self._account.server

    def terminal_info(self):
        return self._terminal

    def account_info(self):
        return self._account

    def symbol_info(self, symbol: str):
        return self._symbols.get(symbol)

    def symbol_select(self, symbol: str, visible: bool):
        return True

    def symbol_info_tick(self, symbol: str):
        return SimpleNamespace(bid=1.1, ask=1.1002, time=1)

    def positions_get(self, symbol: str | None = None):
        if symbol is None:
            positions = []
            for bucket in self._positions.values():
                positions.extend(bucket)
            return positions
        return self._positions.get(symbol, [])

    def order_send(self, request: dict):
        self.sent_requests.append(request)
        return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, price=request["price"], order=123, deal=456)

    def last_error(self):
        return (1, "Success")

    def shutdown(self):
        return None


def _market_snapshot(symbol: str = "EURUSD") -> MarketSnapshot:
    return MarketSnapshot(
        symbol=symbol,
        timestamp=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
        price=1.1001,
        volume=1000.0,
        bid=1.1,
        ask=1.1002,
        source="fixture",
        interval_minutes=1,
        open=1.099,
        high=1.101,
        low=1.098,
    )


def _contest_feature(symbol: str, *, price: float = 100.0, stop_distance: float = 1.0, trend_quality: float = 0.72) -> FeatureVector:
    return FeatureVector(
        symbol=symbol,
        timestamp=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
        latest_price=price,
        fast_ma=price * 1.01,
        slow_ma=price * 0.99,
        momentum_1h=0.02,
        momentum_4h=0.05,
        volatility=0.01,
        pullback=0.01,
        relative_strength=0.03,
        correlation_to_benchmark=0.2,
        rsi=56.0,
        bb_upper=price * 1.02,
        bb_lower=price * 0.98,
        bb_middle=price,
        bb_width=0.04,
        macd_line=0.4,
        macd_signal=0.2,
        macd_histogram=0.2,
        atr=0.8,
        atr_pct=0.008,
        vwap=price * 0.999,
        volume_surge=True,
        volume_surge_ratio=1.4,
        order_book_imbalance=0.15,
        adx=28.0,
        stoch_rsi=44.0,
        spread_bps=1.0,
        expected_edge_bps=40.0,
        trend_quality=trend_quality,
        liquidity_score=0.95,
        risk_efficiency=0.9,
        breakout_level=price * 0.995,
        stop_distance=stop_distance,
        stop_distance_pct=stop_distance / price,
        obv_trend=1.2,
        ichimoku_baseline=price * 0.996,
        ichimoku_conversion=price * 1.001,
        ichimoku_cloud=price * 0.994,
        heikin_ashi_bias=0.01,
        confluence_score=0.85,
        entry_trigger="momentum_continuation",
    )


def _contest_signal(symbol: str, score: float, *, action: str = "buy", regime: str = "trending_up", style: str = "momentum_continuation") -> AlphaSignal:
    return AlphaSignal(
        symbol=symbol,
        action=action,
        style=style,
        score=score,
        regime=regime,
        target_bias=5000.0,
        rationale=[f"{symbol} score {score:.2f}"],
    )


def _contest_strategy_output(symbols: list[str]) -> StrategyOutput:
    features = {symbol: _contest_feature(symbol) for symbol in symbols}
    signals = {
        symbol: _contest_signal(symbol, 0.95 - (index * 0.05))
        for index, symbol in enumerate(symbols)
    }
    regimes = {
        symbol: RegimeState(
            symbol=symbol,
            regime="trending_up",
            trend_score=0.04,
            volatility_score=0.8,
            confidence=0.85,
            rationale=["contest trend"],
        )
        for symbol in symbols
    }
    ranked = []
    for index, symbol in enumerate(symbols, start=1):
        signal = signals[symbol]
        ranked.append(
            SimpleNamespace(
                symbol=signal.symbol,
                action=signal.action,
                style=signal.style,
                regime=signal.regime,
                score=signal.score,
                target_bias=signal.target_bias,
                rank=index,
                accepted=False,
                reject_reason=None,
                rationale=list(signal.rationale),
            )
        )
    return StrategyOutput(
        feature_vectors=features,
        regimes=regimes,
        signals=signals,
        ranked_signals=ranked,
        benchmark_symbol=symbols[0],
    )


def test_mt5_client_preflight_surfaces_terminal_flags_and_symbol_entry_eligibility(monkeypatch):
    from skadooch.data.mt5 import MT5Client
    import skadooch.data.mt5 as mt5_data

    fake_mt5 = _FakeMt5Module()
    fake_mt5._terminal.tradeapi_disabled = True
    fake_mt5._terminal.trade_allowed = False
    fake_mt5._symbols["EURUSD"] = SimpleNamespace(
        name="EURUSD",
        path="Forex\\EURUSD",
        visible=True,
        trade_mode=fake_mt5.SYMBOL_TRADE_MODE_FULL,
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        trade_contract_size=100000.0,
        filling_mode=0,
    )
    fake_mt5._symbols["BTCUSD"] = SimpleNamespace(
        name="BTCUSD",
        path="Crypto\\BTCUSD",
        visible=True,
        trade_mode=fake_mt5.SYMBOL_TRADE_MODE_CLOSEONLY,
        volume_min=0.01,
        volume_max=10.0,
        volume_step=0.01,
        trade_contract_size=1.0,
        filling_mode=0,
    )

    monkeypatch.setattr(mt5_data, "mt5", fake_mt5)

    client = MT5Client(login=4467762, password="secret", server="Headway-Demo")

    status = client.preflight(["EURUSD", "BTCUSD"])

    assert status["connected"] is True
    assert status["can_trade"] is False
    assert status["terminal"]["tradeapi_disabled"] is True
    assert status["symbols"]["EURUSD"]["entry_allowed"] is True
    assert status["symbols"]["BTCUSD"]["entry_allowed"] is False
    assert "terminal trade API disabled" in status["reasons"]


def test_mt5_market_feed_normalizes_broker_server_time_skew():
    from skadooch.data.mt5 import MT5MarketFeed

    reference_now = datetime(2026, 4, 1, 2, 36, 0, tzinfo=UTC)
    skewed_epoch = int((reference_now + timedelta(hours=3)).timestamp())

    normalized = MT5MarketFeed._normalize_epoch_timestamp(skewed_epoch, reference_now=reference_now)

    assert normalized == reference_now


def test_mt5_executor_closes_existing_hedge_position_with_position_ticket(monkeypatch):
    import skadooch.execution.mt5 as mt5_execution

    fake_mt5 = _FakeMt5Module()
    fake_mt5._symbols["EURUSD"] = SimpleNamespace(
        name="EURUSD",
        visible=True,
        trade_mode=fake_mt5.SYMBOL_TRADE_MODE_FULL,
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        trade_contract_size=100000.0,
        filling_mode=0,
    )
    fake_mt5._positions["EURUSD"] = [
        SimpleNamespace(ticket=321, symbol="EURUSD", type=fake_mt5.POSITION_TYPE_BUY, volume=0.5)
    ]
    monkeypatch.setattr(mt5_execution, "mt5", fake_mt5)

    executor = MT5Executor(client=_FakeMT5Client(), mode="mt5-paper")

    result = executor.execute("sell", "EURUSD", 50_000.0, _market_snapshot())

    assert result.accepted is True
    assert fake_mt5.sent_requests[0]["position"] == 321
    assert fake_mt5.sent_requests[0]["volume"] == 0.5


def test_mt5_executor_rejects_multiple_broker_positions_for_same_symbol(monkeypatch):
    import skadooch.execution.mt5 as mt5_execution

    fake_mt5 = _FakeMt5Module()
    fake_mt5._symbols["EURUSD"] = SimpleNamespace(
        name="EURUSD",
        visible=True,
        trade_mode=fake_mt5.SYMBOL_TRADE_MODE_FULL,
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        trade_contract_size=100000.0,
        filling_mode=0,
    )
    fake_mt5._positions["EURUSD"] = [
        SimpleNamespace(ticket=321, symbol="EURUSD", type=fake_mt5.POSITION_TYPE_BUY, volume=0.3),
        SimpleNamespace(ticket=654, symbol="EURUSD", type=fake_mt5.POSITION_TYPE_BUY, volume=0.2),
    ]
    monkeypatch.setattr(mt5_execution, "mt5", fake_mt5)

    executor = MT5Executor(client=_FakeMT5Client(), mode="mt5-paper")

    result = executor.execute("sell", "EURUSD", 50_000.0, _market_snapshot())

    assert result.accepted is False
    assert "multiple MT5 positions" in result.raw["error"]
    assert fake_mt5.sent_requests == []


def test_mt5_executor_maps_symbol_filling_bitmask_to_supported_order_filling(monkeypatch):
    import skadooch.execution.mt5 as mt5_execution

    fake_mt5 = _FakeMt5Module()
    fake_mt5._symbols["EURUSD"] = SimpleNamespace(
        name="EURUSD",
        visible=True,
        trade_mode=fake_mt5.SYMBOL_TRADE_MODE_FULL,
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        trade_contract_size=100000.0,
        filling_mode=3,
        trade_exemode=2,
    )
    monkeypatch.setattr(mt5_execution, "mt5", fake_mt5)

    executor = MT5Executor(client=_FakeMT5Client(), mode="mt5-paper")

    result = executor.execute("buy", "EURUSD", 100000.0, _market_snapshot())

    assert result.accepted is True
    assert fake_mt5.sent_requests[0]["type_filling"] == fake_mt5.ORDER_FILLING_IOC


def test_test_mt5_command_outputs_ascii_json(monkeypatch):
    import skadooch.data.mt5 as mt5_data

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def preflight(self, symbols):
            return {
                "connected": True,
                "can_trade": True,
                "account_login": 4467762,
                "terminal": {"tradeapi_disabled": False, "trade_allowed": True},
                "symbols": {"EURUSD": {"entry_allowed": True}},
                "reasons": [],
            }

    monkeypatch.setattr(mt5_data, "MT5Client", _FakeClient)
    runner = CliRunner()

    result = runner.invoke(app, ["test-mt5"])

    assert result.exit_code == 0
    assert all(ord(ch) < 128 for ch in result.stdout)
    payload = json.loads(result.stdout)
    assert payload["connected"] is True
    assert payload["can_trade"] is True


def test_mt5_status_command_outputs_broker_state_json(monkeypatch):
    import skadooch.data.mt5 as mt5_data
    import skadooch.execution.mt5 as mt5_execution

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

    class _FakeExecutor:
        def __init__(self, client, mode):
            self.client = client
            self.mode = mode

        def get_portfolio_status(self):
            return {
                "balance": 10000.0,
                "equity": 10020.0,
                "positions": {"EURUSD": 100000.0},
                "broker": {"connected": True, "can_trade": False},
            }

    monkeypatch.setattr(mt5_data, "MT5Client", _FakeClient)
    monkeypatch.setattr(mt5_execution, "MT5Executor", _FakeExecutor)
    runner = CliRunner()

    result = runner.invoke(app, ["mt5-status"])

    assert result.exit_code == 0
    assert all(ord(ch) < 128 for ch in result.stdout)
    payload = json.loads(result.stdout)
    assert payload["balance"] == 10000.0
    assert payload["positions"]["EURUSD"] == 100000.0


def test_pipeline_skips_rejected_broker_executions_from_portfolio_state(bullish_basket_snapshots, temp_paths):
    class _RejectingBroker:
        fee_rate = 0.0

        def execute(self, side, symbol, quantity, market):
            return ExecutionResult(
                execution_id=f"reject-{symbol}",
                mode="mt5-paper",
                accepted=False,
                symbol=symbol,
                side=side,
                quantity=quantity,
                fill_price=0.0,
                notional=0.0,
                timestamp=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
                reference="error-mt5",
                raw={"error": "broker rejected"},
            )

    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    pipeline = TradingPipeline(
        config=PipelineConfig(starting_cash=10000.0, profit_target=1000000.0),
        strategy_config=StrategyConfig(confluence_min_signals=0, min_buy_score=0.1, fee_drag_bps=0.0),
        risk_config=RiskConfig(max_position_notional=2_000, total_exposure_cap=0.60, max_positions=3, min_expected_edge_bps=0.0, min_signal_score=0.1),
        ledger=ledger,
        paper_broker=_RejectingBroker(),
        sandbox_executor=SandboxExecutor(
            wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
            artifact_dir=temp_paths["artifact_dir"],
            chain_id=84532,
            risk_router_address="0x0000000000000000000000000000000000000001",
        ),
    )

    cycle = pipeline.run_paper_cycle(bullish_basket_snapshots)
    state = ledger.load_portfolio_state()
    executions = ledger.list_executions()

    assert cycle.executions == []
    assert state is not None
    assert state["equity"] == 10000.0
    assert state["positions"] == {}
    assert executions
    assert all(execution.accepted is False for execution in executions)


def test_reset_mt5_session_archives_ledger_and_seeds_clean_state(temp_paths):
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    ledger.save_portfolio_state(
        {
            "cash": 10000.0,
            "equity": 10000.0,
            "starting_equity": 50000.0,
            "peak_equity": 50000.0,
            "day_pnl": -40000.0,
            "total_pnl": -40000.0,
            "positions": {},
            "position_costs": {},
            "position_meta": {},
            "consecutive_win_cycles": 0,
            "consecutive_loss_cycles": 4,
            "cooldown_remaining_cycles": 10,
            "volatility_pause_until": None,
            "runtime": {"runtime_health": "stale"},
            "goal": {"profit_target": 1000000.0},
        }
    )

    archived = reset_mt5_session(
        ledger=ledger,
        config=PipelineConfig(starting_cash=10000.0, profit_target=1000000.0),
        broker_status={"balance": 10000.0, "equity": 10000.0, "positions": {}},
        archive_dir=Path(temp_paths["artifact_dir"]) / "archives",
    )

    state = ledger.load_portfolio_state()

    assert archived.exists() is True
    assert state["starting_equity"] == 10000.0
    assert state["equity"] == 10000.0
    assert state["total_pnl"] == 0.0
    assert state["cooldown_remaining_cycles"] == 0
    assert state["goal"]["goal_equity"] == 1010000.0


def test_scheduler_mt5_preflight_blocks_when_terminal_cannot_trade(monkeypatch, temp_paths):
    import skadooch.data.mt5 as mt5_data
    import skadooch.execution.mt5 as mt5_execution
    import skadooch.scheduler as scheduler_module

    class _FakeSchedulerClient:
        def __init__(self, *args, **kwargs):
            pass

        def preflight(self, symbols):
            return {
                "connected": True,
                "can_trade": False,
                "reasons": ["terminal trade API disabled"],
                "symbols": {
                    "EURUSD": {"requested": "EURUSD", "resolved": "EURUSD", "entry_allowed": True},
                    "BTCUSD": {"requested": "BTCUSD", "resolved": "BTCUSD", "entry_allowed": False},
                },
                "active_symbols": ["EURUSD"],
            }

        def initialize(self):
            return True

    class _FakeFeed:
        def __init__(self, client, symbols, **kwargs):
            self.client = client
            self.symbols = list(symbols)

    class _FakeExecutor:
        def __init__(self, client, mode):
            self.client = client
            self.mode = mode

        def initialize(self, starting_balance=10_000):
            return None

        def get_portfolio_status(self):
            return {}

    monkeypatch.setattr(mt5_data, "MT5Client", _FakeSchedulerClient)
    monkeypatch.setattr(mt5_data, "MT5MarketFeed", _FakeFeed)
    monkeypatch.setattr(mt5_execution, "MT5Executor", _FakeExecutor)
    monkeypatch.setattr(scheduler_module.signal, "signal", lambda *args, **kwargs: None)

    scheduler = AutonomousScheduler(
        config=SchedulerConfig(
            mode="mt5-paper",
            symbols=["EURUSD", "BTCUSD"],
            artifact_dir=temp_paths["artifact_dir"],
            report_dir=temp_paths["report_dir"],
            mt5_login=4467762,
            mt5_password="secret",
            mt5_server="Headway-Demo",
        ),
        strategy_config=StrategyConfig(),
        risk_config=RiskConfig(),
        kraken_client=object(),
        ledger=LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"]),
    )

    try:
        scheduler._initialize_mt5_runtime()
    except RuntimeError as exc:
        assert "terminal trade API disabled" in str(exc)
    else:
        raise AssertionError("Expected MT5 preflight to block the scheduler")


def test_api_status_surfaces_broker_status_without_cycles(temp_paths):
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    ledger.save_portfolio_state(
        {
            "cash": 10000.0,
            "equity": 10000.0,
            "starting_equity": 10000.0,
            "peak_equity": 10000.0,
            "day_pnl": 0.0,
            "total_pnl": 0.0,
            "positions": {},
            "position_costs": {},
            "position_meta": {},
            "consecutive_win_cycles": 0,
            "consecutive_loss_cycles": 0,
            "cooldown_remaining_cycles": 0,
            "volatility_pause_until": None,
            "runtime": {"runtime_health": "idle", "cycle_count": 0},
            "goal": {"profit_target": 1000000.0, "goal_equity": 1010000.0, "remaining_to_goal": 1000000.0},
            "broker_status": {
                "connected": True,
                "can_trade": False,
                "read_only": True,
                "reasons": ["terminal trade API disabled"],
                "active_symbols": ["EURUSD"],
            },
        }
    )

    app_instance = create_app(
        ledger=ledger,
        report_dir=temp_paths["report_dir"],
        agent_name="Skadooch",
        wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
        social_handle="@bryan_llc14224",
    )
    client = TestClient(app_instance)

    status = client.get("/status")

    assert status.status_code == 200
    assert status.json()["broker_status"]["can_trade"] is False
    assert status.json()["broker_status"]["active_symbols"] == ["EURUSD"]


def test_mt5_symbol_defaults_use_safe_core_profile():
    settings = SimpleNamespace(
        mt5_profile="safe",
        mt5_symbols=[
            "EURUSD",
            "GBPUSD",
            "USDJPY",
            "USDCHF",
            "USDCAD",
            "AUDUSD",
            "NZDUSD",
            "XAUUSD",
            "XAGUSD",
            "XTIUSD",
            "XBRUSD",
            "US500",
            "NAS100",
            "US30",
            "GER40",
            "UK100",
            "BTCUSD",
            "ETHUSD",
        ],
    )

    symbols = _mt5_symbols(settings)

    assert symbols == ["EURUSD", "GBPUSD", "XAUUSD", "XTIUSD", "US500"]


def test_risk_config_clamps_exposure_for_mt5_safe_profile(monkeypatch):
    monkeypatch.setenv("SKADOOCH_MT5_PROFILE", "safe")
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="safe",
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )

    risk = _risk_config(settings)

    assert risk.total_exposure_cap == 0.35
    assert risk.max_symbol_weight == 0.15
    assert risk.drawdown_kill_switch_pct == 0.08
    assert risk.daily_loss_limit_pct == 0.05


def test_risk_config_scales_notional_for_mt5_contest_profile():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )

    risk = _risk_config(settings)

    assert risk.notional_multiplier == 10.0


def test_risk_config_honors_cli_mode_override_for_mt5_profiles():
    settings = SimpleNamespace(
        mode="sandbox",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )

    risk = _risk_config(settings, mode_override="mt5-paper")

    assert risk.notional_multiplier == 10.0


def test_news_fetcher_maps_expanded_tradfi_symbols_to_queries():
    settings = SimpleNamespace(news_api_key=None)
    fetcher = NewsFetcher(settings=settings)

    assert "OPEC" in fetcher._symbol_to_query("XTIUSD")
    assert "Brent" in fetcher._symbol_to_query("XBRUSD")
    assert "Federal Reserve" in fetcher._symbol_to_query("USDJPY")
    assert "Nasdaq" in fetcher._symbol_to_query("NAS100")


def test_strategy_contest_profile_does_not_force_demo_scalp_entries(choppy_basket_snapshots):
    engine = StrategyConfig(confluence_min_signals=3, min_buy_score=0.40, fee_drag_bps=0.0)
    result = __import__("skadooch.strategy.engine", fromlist=["StrategyEngine"]).StrategyEngine(engine).evaluate_market(choppy_basket_snapshots)

    assert all(feature.entry_trigger != "demo_scalp" for feature in result.feature_vectors.values())
    assert not any(signal.action == "buy" for signal in result.ranked_signals)


def test_strategy_config_enables_contest_choppy_probe_for_mt5_contest():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        benchmark_symbol="EURUSD",
    )

    config = _strategy_config(settings)

    assert config.contest_choppy_probe_enabled is True
    assert config.contest_choppy_probe_min_score == 0.55
    assert config.contest_choppy_probe_min_edge_bps == 200.0
    assert config.contest_choppy_probe_min_trend_quality == 0.62
    assert config.contest_choppy_probe_min_confluence == 1


def test_mt5_run_defaults_to_contest_profile_when_profile_env_is_unset(monkeypatch):
    monkeypatch.delenv("SKADOOCH_MT5_PROFILE", raising=False)
    settings = SimpleNamespace(
        mode="paper",
        mt5_profile="safe",
        benchmark_symbol="EURUSD",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )

    strategy = _strategy_config(settings, mode_override="mt5-paper")
    risk = _risk_config(settings, mode_override="mt5-paper")

    assert strategy.contest_choppy_probe_enabled is True
    assert risk.profile == "mt5_contest"


def test_strategy_contest_profile_allows_high_edge_choppy_probe_entries():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        benchmark_symbol="EURUSD",
    )
    engine = StrategyEngine(_strategy_config(settings))
    feature = _contest_feature("US500", price=6545.8, stop_distance=52.3664, trend_quality=0.7013)
    feature.entry_trigger = "none"
    feature.expected_edge_bps = 232.5017
    feature.spread_bps = 1.5
    feature.momentum_1h = 0.0032
    feature.momentum_4h = 0.0098
    regime = RegimeState(
        symbol="US500",
        regime="choppy",
        trend_score=0.01,
        volatility_score=0.8,
        confidence=0.3,
        rationale=["range regime"],
    )

    signal = engine._alpha_signal(feature, regime)

    assert signal.action == "buy"
    assert signal.style == "contest_choppy_probe"
    assert signal.score >= 0.55
    assert any("contest choppy probe" in reason for reason in signal.rationale)


def test_strategy_contest_profile_allows_live_like_low_confluence_choppy_probe_entries():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        benchmark_symbol="EURUSD",
    )
    engine = StrategyEngine(_strategy_config(settings))
    feature = _contest_feature("US500", price=6545.8, stop_distance=52.3664, trend_quality=1.0)
    feature.entry_trigger = "none"
    feature.expected_edge_bps = 232.5026
    feature.spread_bps = 5.5
    feature.fast_ma = feature.latest_price * 1.002
    feature.slow_ma = feature.latest_price
    feature.rsi = 56.0
    feature.macd_histogram = 0.0
    feature.volume_surge = False
    feature.order_book_imbalance = 0.0
    feature.heikin_ashi_bias = 0.0
    feature.stoch_rsi = 50.0
    regime = RegimeState(
        symbol="US500",
        regime="choppy",
        trend_score=0.01,
        volatility_score=0.8,
        confidence=0.3,
        rationale=["range regime"],
    )

    signal = engine._alpha_signal(feature, regime)

    assert signal.action == "buy"
    assert signal.style == "contest_choppy_probe"


def test_risk_config_builds_equity_banded_mt5_contest_profile():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )

    risk = _risk_config(settings)

    assert risk.profile == "mt5_contest"
    assert risk.max_positions == 3
    assert risk.contest_active_symbol_cap == 3
    assert risk.drawdown_kill_switch_pct == 0.20
    assert risk.contest_equity_bands[0].equity_floor == 10_000.0
    assert risk.contest_equity_bands[0].risk_pct == 0.03
    assert risk.contest_equity_bands[-1].notional_cap_multiple == 15.0


def test_risk_engine_bootstrap_sizes_from_realized_balance_and_limits_to_one_symbol():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )
    risk = _risk_config(settings)
    output = _contest_strategy_output(["EURUSD", "GBPUSD", "XAUUSD", "XTIUSD", "US500"])

    assessment = __import__("skadooch.risk.engine", fromlist=["RiskEngine"]).RiskEngine(risk).assess_portfolio(
        strategy_output=output,
        state=PortfolioState(cash=10_000.0, equity=10_000.0, starting_equity=10_000.0, peak_equity=10_000.0),
        mode="mt5-paper",
        evaluated_at=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
    )

    buy_targets = [target for target in assessment.targets if target.side == "buy"]

    assert len(buy_targets) == 1
    assert [target.symbol for target in buy_targets] == ["EURUSD"]
    assert buy_targets[0].contest_band == "bootstrap"
    assert buy_targets[0].quantity == 150.0
    assert buy_targets[0].target_notional == 15000.0
    assert buy_targets[0].target_notional <= 30_000.0


def test_risk_engine_bootstrap_ignores_unrealized_equity_spike_for_stage_sizing():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )
    risk = _risk_config(settings)
    output = _contest_strategy_output(["EURUSD"])

    assessment = __import__("skadooch.risk.engine", fromlist=["RiskEngine"]).RiskEngine(risk).assess_portfolio(
        strategy_output=output,
        state=PortfolioState(
            cash=10_000.0,
            equity=100_000.0,
            starting_equity=10_000.0,
            peak_equity=100_000.0,
            contest_state={"closed_pnl_total": 0.0, "profitable_closes": 0},
        ),
        mode="mt5-paper",
        evaluated_at=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
    )

    buy_targets = [target for target in assessment.targets if target.side == "buy"]

    assert len(buy_targets) == 1
    assert buy_targets[0].contest_band == "bootstrap"
    assert buy_targets[0].quantity == 150.0
    assert buy_targets[0].target_notional == 15000.0


def test_risk_engine_acceleration_stage_scales_to_two_symbols_after_closed_profit_milestone():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )
    risk = _risk_config(settings)
    output = _contest_strategy_output(["EURUSD", "GBPUSD", "XAUUSD", "XTIUSD", "US500"])

    assessment = __import__("skadooch.risk.engine", fromlist=["RiskEngine"]).RiskEngine(risk).assess_portfolio(
        strategy_output=output,
        state=PortfolioState(
            cash=10_620.0,
            equity=10_620.0,
            starting_equity=10_000.0,
            peak_equity=10_620.0,
            realized_pnl=620.0,
            contest_state={
                "closed_pnl_total": 620.0,
                "profitable_closes": 2,
                "loss_closes": 1,
                "last_closed_profit": 340.0,
            },
        ),
        mode="mt5-paper",
        evaluated_at=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
    )

    buy_targets = [target for target in assessment.targets if target.side == "buy"]

    assert len(buy_targets) == 2
    assert [target.symbol for target in buy_targets] == ["EURUSD", "GBPUSD"]
    assert all(target.contest_band == "acceleration" for target in buy_targets)
    assert buy_targets[0].quantity == 318.6
    assert buy_targets[0].target_notional == 31860.0


def test_risk_engine_limits_new_entries_to_one_at_twelve_percent_drawdown():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )
    risk = _risk_config(settings)
    output = _contest_strategy_output(["EURUSD", "GBPUSD", "XAUUSD"])

    assessment = __import__("skadooch.risk.engine", fromlist=["RiskEngine"]).RiskEngine(risk).assess_portfolio(
        strategy_output=output,
        state=PortfolioState(cash=8_800.0, equity=8_800.0, starting_equity=10_000.0, peak_equity=10_000.0),
        mode="mt5-paper",
        evaluated_at=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
    )

    buy_targets = [target for target in assessment.targets if target.side == "buy"]

    assert len(buy_targets) == 1
    assert buy_targets[0].contest_band == "bootstrap"
    assert buy_targets[0].quantity == 37.0
    assert "drawdown" in " ".join(assessment.risk_state.reasons).lower()


def test_risk_engine_contest_hybrid_exit_requires_confirmed_partial_before_stop_promotion():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )
    risk = _risk_config(settings)
    timestamp = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    feature = _contest_feature("EURUSD", price=101.0, stop_distance=1.0)
    output = StrategyOutput(
        feature_vectors={"EURUSD": feature},
        regimes={"EURUSD": RegimeState(symbol="EURUSD", regime="trending_up", trend_score=0.03, volatility_score=0.8, confidence=0.9)},
        signals={"EURUSD": _contest_signal("EURUSD", 0.92)},
        ranked_signals=[],
        benchmark_symbol="EURUSD",
    )

    state = PortfolioState(
        cash=5_000.0,
        equity=10_100.0,
        starting_equity=10_000.0,
        peak_equity=10_100.0,
        positions={"EURUSD": 100.0},
        position_costs={"EURUSD": 100.0},
        position_meta={
            "EURUSD": {
                "opened_at": (timestamp - timedelta(minutes=30)).isoformat(),
                "risk_unit": 1.0,
                "stop_price": 99.0,
                "trailing_stop_price": 98.0,
                "take_profit_1_price": 101.5,
                "take_profit_2_price": 102.5,
            }
        },
    )

    assessment = __import__("skadooch.risk.engine", fromlist=["RiskEngine"]).RiskEngine(risk).assess_portfolio(
        strategy_output=output,
        state=state,
        mode="mt5-paper",
        evaluated_at=timestamp,
    )

    sell_targets = [target for target in assessment.targets if target.side == "sell"]

    assert len(sell_targets) == 1
    assert sell_targets[0].quantity == 25.0
    assert sell_targets[0].stop_price == 99.0

    execution = ExecutionResult(
        execution_id="contest-tp1",
        mode="mt5-paper",
        accepted=True,
        symbol="EURUSD",
        side="sell",
        quantity=25.0,
        fill_price=101.0,
        notional=2525.0,
        timestamp=timestamp,
        reference="tp1-confirmed",
    )

    applied = TradingPipeline._apply_execution(state, execution, 101.0, risk, sell_targets[0])

    assert applied.realized_pnl == 25.0
    assert state.positions["EURUSD"] == 75.0
    assert state.position_meta["EURUSD"]["tp1_hit"] is True
    assert state.position_meta["EURUSD"]["stop_price"] > 100.0


def test_risk_engine_contest_force_flattens_after_intraday_cutoff():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )
    risk = _risk_config(settings)
    feature = _contest_feature("EURUSD", price=100.5, stop_distance=1.0)
    output = StrategyOutput(
        feature_vectors={"EURUSD": feature},
        regimes={"EURUSD": RegimeState(symbol="EURUSD", regime="trending_up", trend_score=0.03, volatility_score=0.8, confidence=0.9)},
        signals={"EURUSD": _contest_signal("EURUSD", 0.92)},
        ranked_signals=[],
        benchmark_symbol="EURUSD",
    )

    state = PortfolioState(
        cash=6_000.0,
        equity=10_050.0,
        starting_equity=10_000.0,
        peak_equity=10_050.0,
        positions={"EURUSD": 50.0},
        position_costs={"EURUSD": 100.0},
        position_meta={"EURUSD": {"opened_at": datetime(2026, 4, 1, 19, 0, tzinfo=UTC).isoformat(), "risk_unit": 1.0}},
    )

    assessment = __import__("skadooch.risk.engine", fromlist=["RiskEngine"]).RiskEngine(risk).assess_portfolio(
        strategy_output=output,
        state=state,
        mode="mt5-paper",
        evaluated_at=datetime(2026, 4, 1, 20, 50, tzinfo=UTC),
    )

    sell_targets = [target for target in assessment.targets if target.side == "sell"]

    assert len(sell_targets) == 1
    assert sell_targets[0].quantity == 50.0
    assert "intraday" in " ".join(sell_targets[0].rationale).lower()


def test_contest_session_window_allows_fx_and_gold_from_0500_utc():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )
    risk = __import__("skadooch.risk.engine", fromlist=["RiskEngine"]).RiskEngine(_risk_config(settings))
    evaluated_at = datetime(2026, 4, 1, 5, 0, tzinfo=UTC)

    assert risk._contest_session_window_open("EURUSD", evaluated_at) is True
    assert risk._contest_session_window_open("XAUUSD", evaluated_at) is True
    assert risk._contest_session_window_open("US500", evaluated_at) is False


def test_mt5_contest_buy_execution_keeps_balance_flat_until_close():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )
    risk = _risk_config(settings)
    state = PortfolioState(
        cash=9998.48,
        equity=9998.48,
        starting_equity=9998.48,
        peak_equity=9998.48,
    )
    target = SimpleNamespace(
        side="buy",
        allocation_reason="contest_choppy_probe in bootstrap",
        stop_price=4643.16,
        take_profit_1_price=4717.92,
        take_profit_2_price=4774.24,
        trailing_stop_price=0.0,
        regime="choppy",
        expected_edge_bps=232.35,
        hold_timeout_minutes=90,
        rationale=["contest choppy probe"],
        risk_unit=37.36,
        contest_band="bootstrap",
        risk_amount=149.98,
        contest_risk_pct=0.015,
        notional_cap=29995.44,
    )
    execution = ExecutionResult(
        execution_id="mt5-open",
        mode="mt5-paper",
        accepted=True,
        symbol="XAUUSD",
        side="buy",
        quantity=4.0,
        fill_price=4680.55,
        notional=18722.2,
        timestamp=datetime(2026, 4, 1, 5, 10, tzinfo=UTC),
        reference="ticket-1",
    )

    TradingPipeline._apply_execution(state, execution, 4680.55, risk, target)

    assert state.cash == 9998.48
    assert state.positions["XAUUSD"] == 4.0
    assert state.position_costs["XAUUSD"] == 4680.55


def test_mt5_contest_mark_to_market_uses_balance_plus_unrealized_pnl():
    settings = SimpleNamespace(
        mode="mt5-paper",
        mt5_profile="contest",
        mt5_leverage=1000.0,
        max_real_risk=0.0,
        total_exposure_cap=0.92,
        max_symbol_weight=0.35,
        max_major_weight=0.40,
        drawdown_kill_switch_pct=0.10,
        daily_loss_limit_pct=0.10,
        execution_stale_after_seconds=180,
        regime_stale_after_seconds=1800,
        stale_position_timeout_minutes=90,
    )
    risk = _risk_config(settings)
    state = PortfolioState(
        cash=9998.48,
        equity=9998.48,
        starting_equity=9998.48,
        peak_equity=9998.48,
        positions={"XAUUSD": 4.0},
        position_costs={"XAUUSD": 4680.55},
        position_meta={"XAUUSD": {"opened_at": datetime(2026, 4, 1, 5, 10, tzinfo=UTC).isoformat()}},
    )
    snapshot = MarketSnapshot(
        symbol="XAUUSD",
        timestamp=datetime(2026, 4, 1, 5, 11, tzinfo=UTC),
        price=4680.24,
        volume=1000.0,
        bid=4680.14,
        ask=4680.34,
        source="fixture",
        interval_minutes=5,
        open=4679.0,
        high=4682.0,
        low=4678.0,
    )
    market = {"XAUUSD": SimpleNamespace(regime=[snapshot], execution=[snapshot], order_book_imbalance=0.0)}

    TradingPipeline._mark_to_market(state, market, risk)

    assert state.equity == 9997.24
    assert state.total_pnl == -1.24


def test_api_status_surfaces_contest_state(temp_paths):
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    ledger.save_portfolio_state(
        {
            "cash": 10000.0,
            "equity": 10250.0,
            "starting_equity": 10000.0,
            "peak_equity": 10300.0,
            "realized_pnl": 250.0,
            "day_pnl": 250.0,
            "total_pnl": 250.0,
            "positions": {},
            "position_costs": {},
            "position_meta": {},
            "consecutive_win_cycles": 0,
            "consecutive_loss_cycles": 0,
            "cooldown_remaining_cycles": 0,
            "volatility_pause_until": None,
            "runtime": {"runtime_health": "healthy", "cycle_count": 3},
            "goal": {"profit_target": 1000000.0, "goal_equity": 1010000.0, "remaining_to_goal": 999750.0},
            "contest_state": {
                "contest_band": "10k-12.5k",
                "next_band_equity": 12500.0,
                "new_entry_risk_scalar": 1.0,
                "realized_pnl": 250.0,
                "unrealized_pnl": 0.0,
            },
        }
    )

    app_instance = create_app(
        ledger=ledger,
        report_dir=temp_paths["report_dir"],
        agent_name="Skadooch",
        wallet_address="0x23327E2aA97f97893D583A97BB997e458713276b",
        social_handle="@bryan_llc14224",
    )
    client = TestClient(app_instance)

    status = client.get("/status")

    assert status.status_code == 200
    assert status.json()["contest_state"]["contest_band"] == "10k-12.5k"
    assert status.json()["contest_state"]["realized_pnl"] == 250.0
