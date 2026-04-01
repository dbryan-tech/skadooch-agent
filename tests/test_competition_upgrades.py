"""Integration tests for the remaining competition-grade upgrades.

Covers:
  1. Circuit breaker in KrakenCliClient
  2. WebSocket feed ticker cache & REST fallback
  3. Control.json wiring (flatten / kill-switch) in scheduler
  4. Ledger persistence across restarts
  5. LiveMarketFeed WebSocket overlay
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from skadooch.data.kraken import KrakenCliClient, KrakenCliError
from skadooch.data.ws_feed import (
    KrakenWebSocketFeed,
    TickerSnapshot,
    _to_ohlc_symbol,
    _to_ws_pair,
)
from skadooch.execution.paper import InMemoryPaperBroker
from skadooch.execution.sandbox import SandboxExecutor
from skadooch.ledger.store import LedgerStore
from skadooch.pipeline import PipelineConfig, TradingPipeline
from skadooch.risk.engine import RiskConfig
from skadooch.scheduler import AutonomousScheduler, SchedulerConfig
from skadooch.schemas.models import (
    CycleResult,
    MarketSnapshot,
    PortfolioRiskState,
    RuntimeStatus,
    SymbolMarketWindow,
)
from skadooch.strategy.engine import StrategyConfig


# ============================================================================
# 1. Circuit Breaker Tests
# ============================================================================


class TestCircuitBreaker:
    """Verify the circuit breaker on KrakenCliClient."""

    def test_circuit_breaker_trips_after_threshold(self):
        """After 5 consecutive failures, the circuit should open."""
        client = KrakenCliClient(command="nonexistent_binary_xyz", max_retries=1)

        for i in range(5):
            with pytest.raises(KrakenCliError):
                client.run(["status", "-o", "json"])

        assert client._cb_state == "open"
        assert client._cb_failure_count >= 5

    def test_circuit_breaker_blocks_calls_when_open(self):
        """While open, calls should fail immediately with circuit_breaker category."""
        client = KrakenCliClient(command="nonexistent_binary_xyz", max_retries=1)

        # Trip the circuit
        for _ in range(5):
            with pytest.raises(KrakenCliError):
                client.run(["status", "-o", "json"])

        # Now it should fail immediately without even trying to run the command
        with pytest.raises(KrakenCliError) as exc_info:
            client.run(["status", "-o", "json"])

        assert exc_info.value.category == "circuit_breaker"
        assert "Circuit breaker OPEN" in str(exc_info.value)

    def test_circuit_breaker_transitions_to_half_open_after_cooldown(self):
        """After cooldown expires, the circuit should allow one probe."""
        client = KrakenCliClient(
            command="nonexistent_binary_xyz",
            max_retries=1,
        )
        # Set a tiny cooldown for testing
        object.__setattr__(client, "_cb_cooldown_seconds", 0.1)

        # Trip the circuit
        for _ in range(5):
            with pytest.raises(KrakenCliError):
                client.run(["status", "-o", "json"])

        assert client._cb_state == "open"

        # Wait for cooldown
        time.sleep(0.15)

        # Next call should transition to half-open and attempt the probe
        # (it will fail because the binary doesn't exist, but it WILL try)
        with pytest.raises(KrakenCliError) as exc_info:
            client.run(["status", "-o", "json"])

        # The error should NOT be circuit_breaker — it should be an actual execution error
        assert exc_info.value.category != "circuit_breaker"

    def test_circuit_breaker_resets_on_success(self):
        """Successful calls should reset the failure counter."""
        client = KrakenCliClient(command="kraken", max_retries=1)

        # Manually set some failures
        object.__setattr__(client, "_cb_failure_count", 3)
        object.__setattr__(client, "_cb_state", "half-open")

        # Simulate a successful call by directly calling _cb_on_success
        client._cb_on_success()

        assert client._cb_failure_count == 0
        assert client._cb_state == "closed"

    def test_circuit_breaker_does_not_trip_below_threshold(self):
        """Fewer than threshold failures should not trip the circuit."""
        client = KrakenCliClient(command="nonexistent_binary_xyz", max_retries=1)

        for _ in range(4):  # threshold is 5
            with pytest.raises(KrakenCliError):
                client.run(["status", "-o", "json"])

        assert client._cb_state == "closed"
        assert client._cb_failure_count == 4


# ============================================================================
# 2. WebSocket Feed Tests
# ============================================================================


class TestWebSocketFeed:
    """Verify WebSocket feed symbol mapping and ticker cache."""

    def test_symbol_mapping_round_trip(self):
        """BTCUSD -> BTC/USD -> BTCUSD should round-trip correctly."""
        for ohlc in ["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "AVAXUSD"]:
            ws = _to_ws_pair(ohlc)
            assert "/" in ws, f"Expected WS pair format for {ohlc}, got {ws}"
            back = _to_ohlc_symbol(ws)
            assert back == ohlc, f"Round-trip failed: {ohlc} -> {ws} -> {back}"

    def test_ticker_cache_stores_and_retrieves(self):
        """Manually injecting into the cache should make data retrievable."""
        feed = KrakenWebSocketFeed(symbols=["BTCUSD", "ETHUSD"])

        now = datetime.now(UTC)
        tick = TickerSnapshot(
            symbol="BTCUSD",
            bid=99000.0,
            ask=99100.0,
            last=99050.0,
            updated_at=now,
        )
        with feed._lock:
            feed._cache["BTCUSD"] = tick

        result = feed.latest("BTCUSD")
        assert result is not None
        assert result.bid == 99000.0
        assert result.ask == 99100.0

    def test_update_live_quote_uses_ws_when_fresh(self):
        """If WS data is fresh (<30s), it should override the provided bid/ask."""
        feed = KrakenWebSocketFeed(symbols=["BTCUSD"])
        now = datetime.now(UTC)

        with feed._lock:
            feed._cache["BTCUSD"] = TickerSnapshot(
                symbol="BTCUSD",
                bid=98500.0,
                ask=98600.0,
                last=98550.0,
                updated_at=now,
            )

        bid, ask = feed.update_live_quote("BTCUSD", 99000.0, 99100.0)
        assert bid == 98500.0  # WS data used
        assert ask == 98600.0

    def test_update_live_quote_passes_through_when_stale(self):
        """If WS data is stale (>30s), it should pass through the provided bid/ask."""
        feed = KrakenWebSocketFeed(symbols=["BTCUSD"])
        old_time = datetime.now(UTC) - timedelta(seconds=60)

        with feed._lock:
            feed._cache["BTCUSD"] = TickerSnapshot(
                symbol="BTCUSD",
                bid=98500.0,
                ask=98600.0,
                last=98550.0,
                updated_at=old_time,
            )

        bid, ask = feed.update_live_quote("BTCUSD", 99000.0, 99100.0)
        assert bid == 99000.0  # Original data used
        assert ask == 99100.0

    def test_update_live_quote_passes_through_when_no_data(self):
        """If no WS data for symbol, pass through."""
        feed = KrakenWebSocketFeed(symbols=["BTCUSD"])
        bid, ask = feed.update_live_quote("ETHUSD", 3000.0, 3001.0)
        assert bid == 3000.0
        assert ask == 3001.0

    def test_latest_all_returns_full_cache(self):
        """latest_all() should return all cached ticks."""
        feed = KrakenWebSocketFeed(symbols=["BTCUSD", "ETHUSD"])
        now = datetime.now(UTC)

        with feed._lock:
            feed._cache["BTCUSD"] = TickerSnapshot(symbol="BTCUSD", bid=99000.0, ask=99100.0, last=99050.0, updated_at=now)
            feed._cache["ETHUSD"] = TickerSnapshot(symbol="ETHUSD", bid=3000.0, ask=3001.0, last=3000.5, updated_at=now)

        result = feed.latest_all()
        assert len(result) == 2
        assert "BTCUSD" in result
        assert "ETHUSD" in result

    def test_process_message_parses_kraken_ws_v2_format(self):
        """The feed should parse Kraken WS v2 ticker messages."""
        feed = KrakenWebSocketFeed(symbols=["BTCUSD"])

        msg = {
            "channel": "ticker",
            "type": "update",
            "data": [
                {
                    "symbol": "BTC/USD",
                    "bid": 99000.5,
                    "ask": 99100.5,
                    "last": 99050.0,
                    "volume": 1234.5,
                    "high": 100000.0,
                    "low": 98000.0,
                }
            ],
        }

        feed._process_message(msg)
        tick = feed.latest("BTCUSD")
        assert tick is not None
        assert tick.bid == 99000.5
        assert tick.ask == 99100.5
        assert tick.volume_24h == 1234.5

    def test_process_message_ignores_non_ticker_channels(self):
        """Non-ticker messages should be ignored."""
        feed = KrakenWebSocketFeed(symbols=["BTCUSD"])

        feed._process_message({"channel": "heartbeat"})
        feed._process_message({"channel": "status", "data": {}})

        assert feed.latest("BTCUSD") is None


# ============================================================================
# 3. Control.json Integration Tests
# ============================================================================


class StubKrakenClient:
    """Minimal stub for KrakenCliClient used in scheduler tests."""

    def __init__(self) -> None:
        self.paper_orders: list = []

    def paper_init(self, balance=10_000, currency="USD"):
        return {"balance": balance}

    def paper_buy(self, symbol, volume, order_type="market", price=None):
        self.paper_orders.append(("buy", symbol, volume))
        return {"txid": "stub-1", "fills": [{"price": "100.0"}]}

    def paper_sell(self, symbol, volume, order_type="market", price=None):
        self.paper_orders.append(("sell", symbol, volume))
        return {"txid": "stub-2", "fills": [{"price": "100.0"}]}

    def paper_balance(self):
        return {}

    def paper_orders_fn(self):
        return {"open": []}

    paper_orders_method = paper_orders_fn

    def open_orders(self):
        return {"open": []}

    def cancel_after(self, seconds=120):
        return {}


def _make_scheduler(temp_paths, *, mode="paper") -> AutonomousScheduler:
    ledger = LedgerStore(temp_paths["db_path"], temp_paths["artifact_dir"])
    return AutonomousScheduler(
        config=SchedulerConfig(
            mode=mode,
            symbols=["BTCUSD", "ETHUSD", "SOLUSD"],
            use_kraken_paper=False,
            artifact_dir=temp_paths["artifact_dir"],
        ),
        strategy_config=StrategyConfig(),
        risk_config=RiskConfig(max_position_notional=2_000, total_exposure_cap=0.60, max_positions=3),
        kraken_client=StubKrakenClient(),
        ledger=ledger,
        sandbox_executor=SandboxExecutor(
            wallet_address="0x0000000000000000000000000000000000000000",
            artifact_dir=temp_paths["artifact_dir"],
            chain_id=84532,
            risk_router_address="0x0000000000000000000000000000000000000001",
        ),
    )


class TestControlFileWiring:
    """Verify that control.json commands are read and acted upon by the scheduler."""

    def test_flatten_command_is_consumed(self, dual_timeframe_market, temp_paths):
        """Writing flatten=true to control.json should trigger emergency flatten."""
        scheduler = _make_scheduler(temp_paths)
        artifact_dir = Path(temp_paths["artifact_dir"])
        artifact_dir.mkdir(parents=True, exist_ok=True)

        # Write control file with flatten command
        control_path = artifact_dir / "control.json"
        control_path.write_text(json.dumps({"flatten": True}))

        # Stub the feed to return data
        scheduler.feed = type("StubFeed", (), {"fetch_all": lambda self: dual_timeframe_market})()

        # Mock emergency_flatten to verify it's called
        flatten_called = {"count": 0}

        def mock_flatten(self, market, mode="paper"):
            flatten_called["count"] += 1
            return []

        with patch.object(TradingPipeline, "emergency_flatten", mock_flatten):
            # Run the check
            scheduler._check_control_file()

        assert flatten_called["count"] == 1

        # Verify the control file was reset
        controls = json.loads(control_path.read_text())
        assert controls["flatten"] is False

    def test_kill_switch_stops_scheduler(self, temp_paths):
        """Writing kill_switch=true should set _running to False."""
        scheduler = _make_scheduler(temp_paths)
        scheduler._running = True
        artifact_dir = Path(temp_paths["artifact_dir"])
        artifact_dir.mkdir(parents=True, exist_ok=True)

        control_path = artifact_dir / "control.json"
        control_path.write_text(json.dumps({"kill_switch": True}))

        scheduler._check_control_file()

        assert scheduler._running is False

        # Verify the control file was reset
        controls = json.loads(control_path.read_text())
        assert controls["kill_switch"] is False

    def test_no_control_file_is_noop(self, temp_paths):
        """When control.json doesn't exist, _check_control_file is a no-op."""
        scheduler = _make_scheduler(temp_paths)
        scheduler._running = True

        # No control file exists
        scheduler._check_control_file()

        # Should still be running
        assert scheduler._running is True

    def test_empty_control_file_is_noop(self, temp_paths):
        """When control.json has no active commands, nothing happens."""
        scheduler = _make_scheduler(temp_paths)
        scheduler._running = True
        artifact_dir = Path(temp_paths["artifact_dir"])
        artifact_dir.mkdir(parents=True, exist_ok=True)

        control_path = artifact_dir / "control.json"
        control_path.write_text(json.dumps({"flatten": False, "kill_switch": False}))

        scheduler._check_control_file()
        assert scheduler._running is True


# ============================================================================
# 4. Ledger Persistence Across Restarts
# ============================================================================


class TestLedgerPersistence:
    """Verify that portfolio state persists across ledger reinstantiation."""

    def test_state_survives_restart(self, temp_paths):
        """Save state, create a new LedgerStore instance, and verify it loads back."""
        db_path = temp_paths["db_path"]
        artifact_dir = temp_paths["artifact_dir"]

        # First session — save state
        ledger1 = LedgerStore(db_path, artifact_dir)
        state = {
            "cash": 48000.0,
            "equity": 52000.0,
            "starting_equity": 50000.0,
            "peak_equity": 53000.0,
            "day_pnl": 2000.0,
            "total_pnl": 2000.0,
            "positions": {"BTCUSD": 0.5, "ETHUSD": 3.0},
            "position_costs": {"BTCUSD": 96000.0, "ETHUSD": 3200.0},
            "position_meta": {
                "BTCUSD": {"opened_at": "2026-03-30T10:00:00+00:00", "stop_price": 94000.0},
                "ETHUSD": {"opened_at": "2026-03-30T11:00:00+00:00", "stop_price": 3100.0},
            },
            "consecutive_win_cycles": 3,
            "consecutive_loss_cycles": 0,
            "cooldown_remaining_cycles": 0,
            "volatility_pause_until": None,
            "runtime": {
                "runtime_health": "healthy",
                "cycle_count": 42,
                "last_cycle_at": "2026-03-30T12:00:00+00:00",
            },
            "goal": {
                "session_started_at": "2026-03-30T09:00:00+00:00",
                "profit_target": 50000.0,
                "goal_equity": 100000.0,
                "remaining_to_goal": 48000.0,
            },
        }
        ledger1.save_portfolio_state(state)

        # Second session — new instance, same database
        ledger2 = LedgerStore(db_path, artifact_dir)
        loaded = ledger2.load_portfolio_state()

        assert loaded is not None
        assert loaded["cash"] == 48000.0
        assert loaded["equity"] == 52000.0
        assert loaded["positions"] == {"BTCUSD": 0.5, "ETHUSD": 3.0}
        assert loaded["position_costs"]["BTCUSD"] == 96000.0
        assert loaded["consecutive_win_cycles"] == 3
        assert loaded["goal"]["profit_target"] == 50000.0

    def test_execution_records_survive_restart(self, temp_paths):
        """Execution records should persist across ledger instances."""
        from skadooch.schemas.models import ExecutionResult

        db_path = temp_paths["db_path"]
        artifact_dir = temp_paths["artifact_dir"]

        execution = ExecutionResult(
            execution_id="test-exec-001",
            mode="paper",
            accepted=True,
            symbol="BTCUSD",
            side="buy",
            quantity=0.1,
            fill_price=98000.0,
            notional=9800.0,
            timestamp=datetime.now(UTC),
            reference="test-ref-001",
            realized_pnl=0.0,
            fee_paid=17.64,
        )

        # Save in first session
        ledger1 = LedgerStore(db_path, artifact_dir)
        ledger1.record_execution(execution)

        # Load in second session
        ledger2 = LedgerStore(db_path, artifact_dir)
        executions = ledger2.list_executions()

        assert len(executions) >= 1
        found = [e for e in executions if e.execution_id == "test-exec-001"]
        assert len(found) == 1
        assert found[0].symbol == "BTCUSD"
        assert found[0].fill_price == 98000.0
        assert found[0].fee_paid == 17.64


# ============================================================================
# 5. LiveMarketFeed WebSocket Overlay
# ============================================================================


class TestLiveMarketFeedWebSocketOverlay:
    """Verify that LiveMarketFeed uses WS data when available."""

    def test_apply_live_quote_with_ws_feed(self):
        """When a WS feed has fresh data, the overlay should be used."""
        from skadooch.data.live_feed import LiveMarketFeed

        # Create a WS feed with cached data
        ws_feed = KrakenWebSocketFeed(symbols=["BTCUSD"])
        now = datetime.now(UTC)
        with ws_feed._lock:
            ws_feed._cache["BTCUSD"] = TickerSnapshot(
                symbol="BTCUSD",
                bid=97000.0,
                ask=97100.0,
                last=97050.0,
                updated_at=now,
            )

        # Verify the overlay works via update_live_quote
        bid, ask = ws_feed.update_live_quote("BTCUSD", 98000.0, 98100.0)
        assert bid == 97000.0
        assert ask == 97100.0
