from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from skadooch.execution.paper import InMemoryPaperBroker
from skadooch.execution.sandbox import SandboxExecutor
from skadooch.ledger.store import LedgerStore
from skadooch.risk.engine import PortfolioState, RiskConfig, RiskEngine
from skadooch.schemas.models import BacktestResult, CycleResult, ExecutionResult, MarketSnapshot
from skadooch.strategy.engine import StrategyConfig, StrategyEngine


def _max_drawdown(curve: list[float]) -> float:
    if not curve:
        return 0.0
    running_max = curve[0]
    worst = 0.0
    for point in curve:
        running_max = max(running_max, point)
        if running_max:
            worst = max(worst, (running_max - point) / running_max)
    return round(worst, 4)


def _normalize_market_input(
    snapshots: dict[str, list[MarketSnapshot]] | list[MarketSnapshot],
) -> dict[str, list[MarketSnapshot]]:
    if isinstance(snapshots, dict):
        return snapshots
    if not snapshots:
        raise ValueError("market input cannot be empty")
    return {snapshots[-1].symbol: snapshots}


@dataclass(slots=True)
class PipelineConfig:
    agent_name: str = "Skadooch"
    report_dir: Path = Path("reports")
    artifact_dir: Path = Path("artifacts")
    starting_cash: float = 10_000.0


class BacktestEngine:
    def __init__(self, strategy_config: StrategyConfig, risk_config: RiskConfig) -> None:
        self.strategy = StrategyEngine(strategy_config)
        self.risk = RiskEngine(risk_config)
        self._slow_window = strategy_config.slow_window

    def run(
        self,
        snapshots: dict[str, list[MarketSnapshot]] | list[MarketSnapshot],
        initial_cash: float = 10_000.0,
    ) -> BacktestResult:
        market = _normalize_market_input(snapshots)
        common_length = min(len(series) for series in market.values())
        symbols = list(market)
        positions = {symbol: {"qty": 0.0, "cost_basis": 0.0} for symbol in symbols}
        cash = initial_cash
        peak_equity = initial_cash
        trade_count = 0
        signals_generated = 0
        kill_switch_triggers = 0
        daily_loss_stops = 0
        equity_curve: list[float] = []
        symbol_attribution = {
            symbol: {"realized_pnl": 0.0, "unrealized_pnl": 0.0, "trades": 0}
            for symbol in symbols
        }

        for index in range(common_length):
            window = {symbol: series[: index + 1] for symbol, series in market.items()}
            latest_prices = {symbol: series[index].price for symbol, series in market.items()}
            equity = cash + sum(positions[symbol]["qty"] * latest_prices[symbol] for symbol in symbols)

            if index + 1 >= self._slow_window:
                strategy_output = self.strategy.evaluate_market(window)
                signals_generated += len(strategy_output.signals)
                assessment = self.risk.assess_portfolio(
                    strategy_output=strategy_output,
                    state=PortfolioState(
                        cash=cash,
                        equity=equity,
                        starting_equity=initial_cash,
                        peak_equity=peak_equity,
                        day_pnl=equity - initial_cash,
                        positions={symbol: positions[symbol]["qty"] for symbol in symbols},
                    ),
                    mode="sandbox",
                    evaluated_at=max(series[index].timestamp for series in market.values()),
                )

                if assessment.risk_state.kill_switch_active:
                    kill_switch_triggers += 1
                if assessment.risk_state.daily_loss_stop:
                    daily_loss_stops += 1

                targets_by_symbol = {target.symbol: target for target in assessment.targets}
                for symbol in symbols:
                    latest = window[symbol][-1]
                    current_qty = positions[symbol]["qty"]
                    current_basis = positions[symbol]["cost_basis"]
                    signal = strategy_output.signals[symbol]
                    target = targets_by_symbol.get(symbol)

                    if target and current_qty == 0 and target.quantity > 0:
                        cost = round(target.quantity * latest.ask, 2)
                        if cost <= cash:
                            cash -= cost
                            positions[symbol] = {"qty": target.quantity, "cost_basis": latest.ask}
                            trade_count += 1
                            symbol_attribution[symbol]["trades"] += 1
                    elif current_qty > 0 and (signal.action == "sell" or target is None):
                        proceeds = round(current_qty * latest.bid, 2)
                        cash += proceeds
                        pnl = round((latest.bid - current_basis) * current_qty, 2)
                        symbol_attribution[symbol]["realized_pnl"] += pnl
                        positions[symbol] = {"qty": 0.0, "cost_basis": 0.0}
                        trade_count += 1
                        symbol_attribution[symbol]["trades"] += 1

            for symbol in symbols:
                qty = positions[symbol]["qty"]
                basis = positions[symbol]["cost_basis"]
                price = latest_prices[symbol]
                symbol_attribution[symbol]["unrealized_pnl"] = round((price - basis) * qty, 2) if qty else 0.0

            equity = cash + sum(positions[symbol]["qty"] * latest_prices[symbol] for symbol in symbols)
            peak_equity = max(peak_equity, equity)
            equity_curve.append(round(equity, 2))

        return BacktestResult(
            initial_cash=initial_cash,
            final_equity=round(equity_curve[-1] if equity_curve else initial_cash, 2),
            trade_count=trade_count,
            max_drawdown=_max_drawdown(equity_curve),
            equity_curve=equity_curve,
            signals_generated=signals_generated,
            symbol_attribution=symbol_attribution,
            risk_summary={
                "kill_switch_triggers": kill_switch_triggers,
                "daily_loss_stops": daily_loss_stops,
            },
        )


@dataclass(slots=True)
class TradingPipeline:
    config: PipelineConfig
    strategy_config: StrategyConfig
    risk_config: RiskConfig
    ledger: LedgerStore
    paper_broker: InMemoryPaperBroker
    sandbox_executor: SandboxExecutor
    strategy: StrategyEngine = field(init=False)
    risk: RiskEngine = field(init=False)

    def __post_init__(self) -> None:
        self.strategy = StrategyEngine(self.strategy_config)
        self.risk = RiskEngine(self.risk_config)

    def run_paper_cycle(self, snapshots: dict[str, list[MarketSnapshot]] | list[MarketSnapshot]) -> CycleResult:
        return self._run_cycle(snapshots, mode="paper")

    def run_sandbox_cycle(self, snapshots: dict[str, list[MarketSnapshot]] | list[MarketSnapshot]) -> CycleResult:
        return self._run_cycle(snapshots, mode="sandbox")

    def _run_cycle(
        self,
        snapshots: dict[str, list[MarketSnapshot]] | list[MarketSnapshot],
        mode: str,
    ) -> CycleResult:
        market = _normalize_market_input(snapshots)
        state = self._load_state(market)
        pre_cycle_equity = state.equity
        strategy_output = self.strategy.evaluate_market(market)
        assessment = self.risk.assess_portfolio(
            strategy_output=strategy_output,
            state=state,
            mode=mode,
            evaluated_at=max(series[-1].timestamp for series in market.values()),
        )

        executions: list[ExecutionResult] = []
        validation_bundles = []
        for target in assessment.targets:
            feature = strategy_output.feature_vectors[target.symbol]
            regime = strategy_output.regimes[target.symbol]
            signal = strategy_output.signals[target.symbol]
            if mode == "sandbox":
                execution, bundle, artifact = self.sandbox_executor.execute_target(
                    feature_vector=feature,
                    regime_state=regime,
                    alpha_signal=signal,
                    portfolio_target=target,
                    risk_state=assessment.risk_state,
                )
                self.ledger.record_artifact(artifact)
                validation_bundles.append(bundle)
            else:
                quantity = target.quantity
                if target.side == "buy":
                    affordable_quantity = self._max_affordable_quantity(state.cash, market[target.symbol][-1].ask)
                    quantity = min(quantity, affordable_quantity)
                if quantity <= 0:
                    continue
                execution = self.paper_broker.execute(target.side, target.symbol, quantity, market[target.symbol][-1])
            execution = self._apply_execution(state, execution, market[target.symbol][-1].price)
            self.ledger.record_execution(execution)
            executions.append(execution)

        self._update_cycle_state(state, pre_cycle_equity, market, executions)
        self.ledger.save_portfolio_state(self._state_payload(state))
        cycle = CycleResult(
            cycle_id=f"cycle-{uuid4().hex[:12]}",
            mode=mode,
            timestamp=datetime.now(UTC),
            risk_state=assessment.risk_state,
            regimes={symbol: regime.regime for symbol, regime in strategy_output.regimes.items()},
            targets=assessment.targets,
            executions=executions,
            validation_bundles=validation_bundles,
        )
        self.ledger.record_cycle(cycle)
        return cycle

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
                positions={symbol: float(quantity) for symbol, quantity in stored.get("positions", {}).items()},
                position_costs={
                    symbol: float(cost)
                    for symbol, cost in stored.get("position_costs", {}).items()
                },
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
        prices = {symbol: series[-1].price for symbol, series in market.items()}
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
            "positions": {symbol: round(quantity, 6) for symbol, quantity in state.positions.items() if quantity},
            "position_costs": {
                symbol: round(cost, 6) for symbol, cost in state.position_costs.items() if state.positions.get(symbol, 0) > 0
            },
            "consecutive_loss_cycles": state.consecutive_loss_cycles,
            "cooldown_remaining_cycles": state.cooldown_remaining_cycles,
        }

    @staticmethod
    def _apply_execution(
        state: PortfolioState,
        execution: ExecutionResult,
        mark_price: float,
    ) -> ExecutionResult:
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
        self,
        state: PortfolioState,
        pre_cycle_equity: float,
        market: dict[str, list[MarketSnapshot]],
        executions: list[ExecutionResult],
    ) -> None:
        self._mark_to_market(state, market)
        cycle_pnl = round(state.equity - pre_cycle_equity, 2)
        realized_cycle_pnl = round(sum(execution.realized_pnl for execution in executions), 2)
        if realized_cycle_pnl < 0:
            state.consecutive_loss_cycles += 1
            state.cooldown_remaining_cycles = self.risk_config.cooldown_cycles
            return
        if state.cooldown_remaining_cycles > 0:
            state.cooldown_remaining_cycles = max(state.cooldown_remaining_cycles - 1, 0)
        if cycle_pnl >= 0 or realized_cycle_pnl >= 0:
            state.consecutive_loss_cycles = 0
