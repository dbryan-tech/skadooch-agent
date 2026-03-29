"""Autonomous trading scheduler.

This is the heart of Skadooch — an infinite loop that:
1. Fetches live market data from Kraken CLI
2. Evaluates the strategy engine (multi-indicator analysis)
3. Assesses risk (drawdown, daily loss, exposure limits)
4. Executes trades (paper or live via Kraken CLI)
5. Records results (ledger, validation artifacts)
6. Repeats every N seconds

Designed for resilience: single cycle failures don't crash the agent.
Graceful shutdown on SIGINT/SIGTERM.
"""

from __future__ import annotations

import json
import logging
import signal
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from skadooch.data.kraken import KrakenCliClient
from skadooch.data.live_feed import LiveMarketFeed
from skadooch.data.prism import PrismClient
from skadooch.execution.live import KrakenLiveExecutor
from skadooch.execution.sandbox import SandboxExecutor
from skadooch.ledger.store import LedgerStore
from skadooch.risk.engine import PortfolioState, RiskConfig, RiskEngine
from skadooch.schemas.models import CycleResult, ExecutionResult, MarketSnapshot, to_dict
from skadooch.strategy.engine import StrategyConfig, StrategyEngine

logger = logging.getLogger("skadooch.scheduler")


@dataclass(slots=True)
class SchedulerConfig:
    mode: str = "paper"  # "paper", "live", or "sandbox"
    cycle_interval_seconds: int = 300  # 5 minutes
    symbols: list[str] = field(default_factory=lambda: ["BTCUSD", "ETHUSD", "SOLUSD"])
    starting_cash: float = 10_000.0
    artifact_dir: Path = Path("artifacts")
    report_dir: Path = Path("reports")
    log_file: Path | None = None


class AutonomousScheduler:
    """Runs the trading agent in a continuous loop."""

    def __init__(
        self,
        config: SchedulerConfig,
        strategy_config: StrategyConfig,
        risk_config: RiskConfig,
        kraken_client: KrakenCliClient,
        ledger: LedgerStore,
        sandbox_executor: SandboxExecutor | None = None,
        prism_client: PrismClient | None = None,
    ) -> None:
        self.config = config
        self.strategy = StrategyEngine(strategy_config)
        self.risk = RiskEngine(risk_config)
        self.ledger = ledger
        self.sandbox_executor = sandbox_executor
        self.prism_client = prism_client

        self.feed = LiveMarketFeed(
            client=kraken_client,
            symbols=config.symbols,
            window_size=48,
        )
        self.executor = KrakenLiveExecutor(
            client=kraken_client,
            mode=config.mode if config.mode != "sandbox" else "paper",
        )

        self._running = False
        self._cycle_count = 0
        self._total_trades = 0
        self._start_time: datetime | None = None

    def run(self) -> None:
        """Start the autonomous trading loop."""
        self._running = True
        self._start_time = datetime.now(UTC)
        signal.signal(signal.SIGINT, self._shutdown_handler)
        signal.signal(signal.SIGTERM, self._shutdown_handler)

        logger.info("=" * 60)
        logger.info("🚀 SKADOOCH AUTONOMOUS TRADER STARTING")
        logger.info("   Mode: %s", self.config.mode.upper())
        logger.info("   Symbols: %s", ", ".join(self.config.symbols))
        logger.info("   Cycle interval: %ds", self.config.cycle_interval_seconds)
        logger.info("   Starting cash: $%.2f", self.config.starting_cash)
        logger.info("=" * 60)

        # Initialize paper trading if needed
        if self.config.mode in ("paper", "sandbox"):
            self.executor.initialize(self.config.starting_cash)

        while self._running:
            cycle_start = time.monotonic()
            self._cycle_count += 1

            try:
                result = self._run_cycle()
                self._log_cycle_result(result)
            except Exception as exc:
                logger.error("cycle %d FAILED: %s", self._cycle_count, exc, exc_info=True)

            # Wait for next cycle
            elapsed = time.monotonic() - cycle_start
            sleep_time = max(0, self.config.cycle_interval_seconds - elapsed)
            if sleep_time > 0 and self._running:
                logger.info("💤 sleeping %.0fs until next cycle...", sleep_time)
                # Sleep in small increments so we can respond to shutdown signals
                end_sleep = time.monotonic() + sleep_time
                while time.monotonic() < end_sleep and self._running:
                    time.sleep(min(5.0, end_sleep - time.monotonic()))

        logger.info("=" * 60)
        logger.info("🛑 SKADOOCH SHUTDOWN COMPLETE")
        logger.info("   Total cycles: %d", self._cycle_count)
        logger.info("   Total trades: %d", self._total_trades)
        if self._start_time:
            runtime = (datetime.now(UTC) - self._start_time).total_seconds()
            logger.info("   Runtime: %.0f minutes", runtime / 60)
        logger.info("=" * 60)

    def _run_cycle(self) -> CycleResult:
        """Execute a single trading cycle."""
        now = datetime.now(UTC)
        cycle_id = f"cycle-{uuid4().hex[:12]}"
        logger.info("─" * 40)
        logger.info("📊 CYCLE %d [%s] at %s", self._cycle_count, cycle_id, now.strftime("%H:%M:%S UTC"))

        # Step 1: Fetch market data
        market = self.feed.fetch_all()
        if not market:
            logger.warning("no market data available, skipping cycle")
            return self._empty_cycle(cycle_id, now)

        logger.info("   📈 Data: %s", ", ".join(f"{s}={len(w)} candles" for s, w in market.items()))

        # Step 1.5: PRISM API Enrichment
        if self.prism_client:
            try:
                sentiment = self.prism_client.get_fear_greed_index()
                logger.info("   🧠 PRISM Market Sentiment: %s (Value: %s)", sentiment.get("classification"), sentiment.get("value"))
            except Exception as exc:
                logger.warning("   ⚠️ PRISM API error: %s", exc)

        # Step 2: Load portfolio state
        state = self._load_state(market)
        pre_cycle_equity = state.equity
        logger.info("   💰 Portfolio: cash=$%.2f equity=$%.2f", state.cash, state.equity)

        # Step 3: Evaluate strategy
        try:
            strategy_output = self.strategy.evaluate_market(market)
        except ValueError as exc:
            logger.warning("strategy evaluation failed: %s", exc)
            return self._empty_cycle(cycle_id, now)

        for symbol, regime in strategy_output.regimes.items():
            signal = strategy_output.signals[symbol]
            features = strategy_output.feature_vectors[symbol]
            logger.info(
                "   %s: regime=%s action=%s score=%.2f RSI=%.1f MACD_H=%.4f ADX=%.1f",
                symbol, regime.regime, signal.action, signal.score,
                features.rsi, features.macd_histogram, features.adx,
            )

        # Step 4: Risk assessment
        assessment = self.risk.assess_portfolio(
            strategy_output=strategy_output,
            state=state,
            mode=self.config.mode,
            evaluated_at=now,
        )

        if assessment.risk_state.kill_switch_active:
            logger.warning("   ⚠️ KILL SWITCH ACTIVE — no new trades")
        if assessment.risk_state.daily_loss_stop:
            logger.warning("   ⚠️ DAILY LOSS STOP — no new trades")
        if assessment.risk_state.cooldown_active:
            logger.info("   ⏳ Cooldown active")

        # Step 5: Execute trades
        executions: list[ExecutionResult] = []
        validation_bundles = []

        for target in assessment.targets:
            latest_snapshot = market[target.symbol][-1]

            # Adjust quantity for paper mode affordability
            quantity = target.quantity
            if target.side == "buy":
                affordable = self._max_affordable_quantity(state.cash, latest_snapshot.ask)
                quantity = min(quantity, affordable)

            if quantity <= 0:
                logger.info("   ⏭️ Skip %s %s: quantity=0", target.side, target.symbol)
                continue

            # Execute the trade
            execution = self.executor.execute(
                side=target.side,
                symbol=target.symbol,
                quantity=quantity,
                market=latest_snapshot,
            )

            if execution.accepted:
                execution = self._apply_execution(state, execution, latest_snapshot.price)
                self.ledger.record_execution(execution)
                executions.append(execution)
                self._total_trades += 1
                logger.info(
                    "   ✅ %s %s %.6f %s @ %.2f (notional=$%.2f)",
                    execution.mode.upper(), execution.side.upper(),
                    execution.quantity, execution.symbol,
                    execution.fill_price, execution.notional,
                )

                # Generate validation artifacts for sandbox mode
                if self.config.mode == "sandbox" and self.sandbox_executor:
                    feature = strategy_output.feature_vectors[target.symbol]
                    regime = strategy_output.regimes[target.symbol]
                    signal = strategy_output.signals[target.symbol]
                    _, bundle, artifact = self.sandbox_executor.execute_target(
                        feature_vector=feature,
                        regime_state=regime,
                        alpha_signal=signal,
                        portfolio_target=target,
                        risk_state=assessment.risk_state,
                    )
                    self.ledger.record_artifact(artifact)
                    validation_bundles.append(bundle)
            else:
                logger.warning("   ❌ Trade REJECTED: %s", execution.raw.get("error", "unknown"))

        # Step 6: Update state and record
        self._update_cycle_state(state, pre_cycle_equity, market, executions)
        self.ledger.save_portfolio_state(self._state_payload(state))

        # Refresh dead man's switch
        self.executor.refresh_dead_man_switch()

        cycle_result = CycleResult(
            cycle_id=cycle_id,
            mode=self.config.mode,
            timestamp=now,
            risk_state=assessment.risk_state,
            regimes={s: r.regime for s, r in strategy_output.regimes.items()},
            targets=assessment.targets,
            executions=executions,
            validation_bundles=validation_bundles,
        )
        self.ledger.record_cycle(cycle_result)

        pnl = round(state.equity - pre_cycle_equity, 2)
        total_pnl = round(state.equity - (state.starting_equity or self.config.starting_cash), 2)
        logger.info(
            "   📊 Cycle PnL: $%.2f | Total PnL: $%.2f | Equity: $%.2f | Drawdown: %.2f%%",
            pnl, total_pnl, state.equity, assessment.risk_state.drawdown * 100,
        )

        return cycle_result

    def _log_cycle_result(self, result: CycleResult) -> None:
        """Write cycle result to a log file for persistence."""
        log_dir = self.config.artifact_dir / "cycles"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{result.cycle_id}.json"
        try:
            log_path.write_text(json.dumps(to_dict(result), indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug("failed to write cycle log: %s", exc)

    def _empty_cycle(self, cycle_id: str, now: datetime) -> CycleResult:
        from skadooch.schemas.models import PortfolioRiskState
        return CycleResult(
            cycle_id=cycle_id,
            mode=self.config.mode,
            timestamp=now,
            risk_state=PortfolioRiskState(
                approved=False,
                kill_switch_active=False,
                cooldown_active=False,
                daily_loss_stop=False,
                drawdown=0.0,
                total_target_weight=0.0,
                total_target_notional=0.0,
                live_allowed=True,
                reasons=["no market data available"],
            ),
            regimes={},
        )

    def _load_state(self, market: dict[str, list[MarketSnapshot]]) -> PortfolioState:
        stored = self.ledger.load_portfolio_state()
        if stored is None:
            state = PortfolioState(
                cash=self.config.starting_cash,
                equity=self.config.starting_cash,
                starting_equity=self.config.starting_cash,
                peak_equity=self.config.starting_cash,
            )
        else:
            state = PortfolioState(
                cash=stored["cash"],
                equity=stored["equity"],
                starting_equity=stored.get("starting_equity"),
                peak_equity=stored.get("peak_equity"),
                day_pnl=stored.get("day_pnl", 0.0),
                positions={s: float(q) for s, q in stored.get("positions", {}).items()},
                position_costs={s: float(c) for s, c in stored.get("position_costs", {}).items()},
                consecutive_loss_cycles=stored.get("consecutive_loss_cycles", 0),
                cooldown_remaining_cycles=stored.get("cooldown_remaining_cycles", 0),
            )
        self._mark_to_market(state, market)
        return state

    @staticmethod
    def _max_affordable_quantity(cash: float, ask: float, fee_rate: float = 0.0026) -> float:
        if cash <= 0 or ask <= 0:
            return 0.0
        return max(round(cash / (ask * (1 + fee_rate)), 6), 0.0)

    @staticmethod
    def _mark_to_market(state: PortfolioState, market: dict[str, list[MarketSnapshot]]) -> None:
        prices = {s: series[-1].price for s, series in market.items()}
        equity = state.cash
        for symbol, quantity in state.positions.items():
            if symbol in prices:
                equity += quantity * prices[symbol]
        state.equity = round(equity, 2)
        state.peak_equity = max(state.peak_equity or state.equity, state.equity)
        baseline = state.starting_equity or state.equity
        state.day_pnl = round(state.equity - baseline, 2)

    @staticmethod
    def _state_payload(state: PortfolioState) -> dict:
        return {
            "cash": round(state.cash, 2),
            "equity": round(state.equity, 2),
            "starting_equity": round(state.starting_equity or state.equity, 2),
            "peak_equity": round(state.peak_equity or state.equity, 2),
            "day_pnl": round(state.day_pnl, 2),
            "positions": {s: round(q, 6) for s, q in state.positions.items() if q},
            "position_costs": {
                s: round(c, 6) for s, c in state.position_costs.items()
                if state.positions.get(s, 0) > 0
            },
            "consecutive_loss_cycles": state.consecutive_loss_cycles,
            "cooldown_remaining_cycles": state.cooldown_remaining_cycles,
        }

    @staticmethod
    def _apply_execution(state: PortfolioState, execution: ExecutionResult, mark_price: float) -> ExecutionResult:
        current_quantity = state.positions.get(execution.symbol, 0.0)
        current_cost = state.position_costs.get(execution.symbol, 0.0)

        if execution.side == "buy":
            state.cash = round(state.cash - execution.notional, 2)
            new_quantity = round(current_quantity + execution.quantity, 6)
            new_cost = execution.notional / execution.quantity if execution.quantity else execution.fill_price
            if current_quantity > 0 and new_quantity > 0:
                new_cost = ((current_quantity * current_cost) + execution.notional) / new_quantity
            state.positions[execution.symbol] = new_quantity
            state.position_costs[execution.symbol] = round(new_cost, 6)
            execution.unrealized_pnl = round((mark_price - new_cost) * execution.quantity, 2)
            return execution

        sold_quantity = min(execution.quantity, current_quantity)
        state.cash = round(state.cash + execution.notional, 2)
        execution.realized_pnl = round(execution.notional - (current_cost * sold_quantity), 2)
        remaining_quantity = round(current_quantity - sold_quantity, 6)
        if remaining_quantity <= 0:
            state.positions.pop(execution.symbol, None)
            state.position_costs.pop(execution.symbol, None)
        else:
            state.positions[execution.symbol] = remaining_quantity
        return execution

    def _update_cycle_state(
        self, state: PortfolioState, pre_equity: float,
        market: dict[str, list[MarketSnapshot]], executions: list[ExecutionResult],
    ) -> None:
        self._mark_to_market(state, market)
        realized = round(sum(e.realized_pnl for e in executions), 2)
        cycle_pnl = round(state.equity - pre_equity, 2)
        if realized < 0:
            state.consecutive_loss_cycles += 1
            state.cooldown_remaining_cycles = 2
        else:
            if state.cooldown_remaining_cycles > 0:
                state.cooldown_remaining_cycles = max(state.cooldown_remaining_cycles - 1, 0)
            if cycle_pnl >= 0 or realized >= 0:
                state.consecutive_loss_cycles = 0

    def _shutdown_handler(self, signum: int, frame: Any) -> None:
        logger.info("🛑 Shutdown signal received (signal=%d), finishing current cycle...", signum)
        self._running = False
