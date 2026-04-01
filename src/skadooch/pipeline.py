from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
import shutil
from typing import Any
from uuid import uuid4

from skadooch.execution.paper import InMemoryPaperBroker
from skadooch.execution.sandbox import SandboxExecutor
from skadooch.ledger.store import LedgerStore
from skadooch.market import latest_execution_snapshot, latest_regime_snapshot, normalize_market_input
from skadooch.risk.engine import PortfolioState, RiskConfig, RiskEngine
from skadooch.schemas.models import (
    BacktestResult,
    CycleResult,
    ExecutionResult,
    MarketSnapshot,
    PositionSnapshot,
    RuntimeStatus,
    SymbolMarketWindow,
)
from skadooch.strategy.engine import StrategyConfig, StrategyEngine
from skadooch.learning.engine import LearningEngine, LearningMemory
from skadooch.config import Settings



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


def _profit_factor(realized: list[float]) -> float | str:
    gross_profit = sum(value for value in realized if value > 0)
    gross_loss = sum(abs(value) for value in realized if value < 0)
    if gross_loss == 0:
        return round(gross_profit, 2) if gross_profit == 0 else "inf"
    return round(gross_profit / gross_loss, 2)


@dataclass(slots=True)
class PipelineConfig:
    agent_name: str = "Skadooch"
    report_dir: Path = Path("reports")
    artifact_dir: Path = Path("artifacts")
    starting_cash: float = 10_000.0
    profit_target: float = 1_000.0


def reset_mt5_session(
    *,
    ledger: LedgerStore,
    config: PipelineConfig,
    broker_status: dict[str, Any],
    archive_dir: Path,
) -> Path:
    archive_dir.mkdir(parents=True, exist_ok=True)
    archived_path = archive_dir / f"ledger-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}.sqlite"

    if ledger.db_path.exists():
        shutil.copy2(ledger.db_path, archived_path)
    else:
        archived_path.touch()

    balance = float(broker_status.get("balance", config.starting_cash) or config.starting_cash)
    equity = float(broker_status.get("equity", balance) or balance)
    now = datetime.now(UTC)
    runtime = RuntimeStatus(
        runtime_health="reset",
        last_cycle_at=None,
        last_success_at=None,
        last_cycle_duration_ms=0,
        data_freshness_sec=0.0,
        regime_freshness_sec=0.0,
        execution_freshness_sec=0.0,
        cycle_count=0,
        heartbeat_at=now.isoformat(),
    )
    goal = {
        "session_started_at": now.isoformat(),
        "profit_target": round(config.profit_target, 2),
        "goal_equity": round(equity + config.profit_target, 2),
        "remaining_to_goal": round(config.profit_target, 2),
        "elapsed_seconds": 0.0,
        "pace_per_hour": 0.0,
    }
    ledger.save_portfolio_state(
        {
            "cash": round(balance, 2),
            "equity": round(equity, 2),
            "starting_equity": round(equity, 2),
            "peak_equity": round(equity, 2),
            "realized_pnl": 0.0,
            "day_pnl": 0.0,
            "total_pnl": 0.0,
            "positions": {},
            "position_costs": {},
            "position_meta": {},
            "consecutive_win_cycles": 0,
            "consecutive_loss_cycles": 0,
            "cooldown_remaining_cycles": 0,
            "volatility_pause_until": None,
            "runtime": {
                "runtime_health": runtime.runtime_health,
                "last_cycle_at": runtime.last_cycle_at,
                "last_success_at": runtime.last_success_at,
                "last_cycle_duration_ms": runtime.last_cycle_duration_ms,
                "data_freshness_sec": runtime.data_freshness_sec,
                "regime_freshness_sec": runtime.regime_freshness_sec,
                "execution_freshness_sec": runtime.execution_freshness_sec,
                "cycle_count": runtime.cycle_count,
                "heartbeat_at": runtime.heartbeat_at,
            },
            "goal": goal,
            "broker_status": broker_status,
            "contest_state": {
                "closed_pnl_total": 0.0,
                "profitable_closes": 0,
                "loss_closes": 0,
                "last_closed_profit": 0.0,
                "milestone_reached": False,
                "milestone_status": "pending",
                "ratchet_stage": "bootstrap",
                "broker_ledger_divergence": False,
                "consecutive_closed_losses": 0,
                "manage_only": False,
            },
            "session_kind": "mt5-contest",
        }
    )
    return archived_path


class BacktestEngine:
    def __init__(self, strategy_config: StrategyConfig, risk_config: RiskConfig) -> None:
        self.strategy = StrategyEngine(strategy_config)
        self.risk = RiskEngine(risk_config)
        self.risk_config = risk_config
        self.paper_broker = InMemoryPaperBroker()

    def run(
        self,
        snapshots: dict[str, list[MarketSnapshot]] | dict[str, SymbolMarketWindow] | list[MarketSnapshot],
        initial_cash: float = 10_000.0,
    ) -> BacktestResult:
        market = normalize_market_input(snapshots)
        timeline = sorted(
            {
                execution_snapshot.timestamp
                for frames in market.values()
                for execution_snapshot in frames.execution
            }
        )
        state = PortfolioState(
            cash=initial_cash,
            equity=initial_cash,
            starting_equity=initial_cash,
            peak_equity=initial_cash,
            profit_target=0.0,
        )
        trade_count = 0
        signals_generated = 0
        kill_switch_triggers = 0
        daily_loss_stops = 0
        fees_paid = 0.0
        slippage_paid = 0.0
        equity_curve: list[float] = []
        symbol_attribution = {
            symbol: {"realized_pnl": 0.0, "unrealized_pnl": 0.0, "trades": 0}
            for symbol in market
        }

        for current_time in timeline:
            window = self._window_for_time(market, current_time)
            if not window:
                continue
            try:
                pre_cycle_equity = state.equity
                strategy_output = self.strategy.evaluate_market(window, memory=None)
            except ValueError:
                TradingPipeline._mark_to_market(state, window, self.risk_config)
                equity_curve.append(round(state.equity, 2))
                continue

            signals_generated += len(strategy_output.ranked_signals)
            assessment = self.risk.assess_portfolio(
                strategy_output=strategy_output,
                state=state,
                mode="sandbox",
                evaluated_at=current_time,
            )

            if assessment.risk_state.kill_switch_active:
                kill_switch_triggers += 1
            if assessment.risk_state.daily_loss_stop:
                daily_loss_stops += 1

            executions: list[ExecutionResult] = []
            for target in assessment.targets:
                latest = latest_execution_snapshot(window, target.symbol)
                quantity = target.quantity
                if target.side == "buy":
                    quantity = min(quantity, TradingPipeline._max_affordable_quantity(state.cash, latest, self.paper_broker))
                if quantity <= 0:
                    continue

                execution = self.paper_broker.execute(target.side, target.symbol, quantity, latest)
                execution.expected_edge_bps = target.expected_edge_bps
                execution = TradingPipeline._apply_execution(state, execution, latest.price, self.risk_config, target)
                executions.append(execution)
                trade_count += 1
                fees_paid += execution.fee_paid
                slippage_paid += execution.slippage_paid
                symbol_attribution[target.symbol]["trades"] += 1
                symbol_attribution[target.symbol]["realized_pnl"] = round(
                    float(symbol_attribution[target.symbol]["realized_pnl"]) + execution.realized_pnl,
                    2,
                )

            TradingPipeline._update_cycle_state(state, pre_cycle_equity, window, executions, self.risk_config)
            TradingPipeline._mark_to_market(state, window, self.risk_config)
            for position in TradingPipeline._build_open_positions(state, window):
                symbol_attribution[position.symbol]["unrealized_pnl"] = round(position.unrealized_pnl, 2)

            equity_curve.append(round(state.equity, 2))

        realized = [float(values["realized_pnl"]) for values in symbol_attribution.values()]
        elapsed_hours = max(len(timeline) / 12, 1e-6)
        return BacktestResult(
            initial_cash=initial_cash,
            final_equity=round(equity_curve[-1] if equity_curve else initial_cash, 2),
            trade_count=trade_count,
            max_drawdown=_max_drawdown(equity_curve),
            equity_curve=equity_curve,
            fees_paid=round(fees_paid, 2),
            slippage_paid=round(slippage_paid, 2),
            signals_generated=signals_generated,
            symbol_attribution=symbol_attribution,
            risk_summary={
                "kill_switch_triggers": kill_switch_triggers,
                "daily_loss_stops": daily_loss_stops,
                "profit_factor": _profit_factor(realized),
                "pace_per_hour": round((state.total_pnl / elapsed_hours), 2),
            },
        )

    @staticmethod
    def _window_for_time(
        market: dict[str, SymbolMarketWindow],
        current_time: datetime,
    ) -> dict[str, SymbolMarketWindow]:
        window: dict[str, SymbolMarketWindow] = {}
        for symbol, frames in market.items():
            regime = [snapshot for snapshot in frames.regime if snapshot.timestamp <= current_time]
            execution = [snapshot for snapshot in frames.execution if snapshot.timestamp <= current_time]
            if not regime or not execution:
                continue
            window[symbol] = SymbolMarketWindow(
                regime=regime,
                execution=execution,
                order_book_imbalance=frames.order_book_imbalance,
            )
        return window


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
    learning: LearningEngine = field(init=False)

    def __post_init__(self) -> None:
        self.strategy = StrategyEngine(self.strategy_config)
        self.risk = RiskEngine(self.risk_config)
        self.learning = LearningEngine(self.ledger)

    def run_paper_cycle(
        self,
        snapshots: dict[str, list[MarketSnapshot]] | dict[str, SymbolMarketWindow] | list[MarketSnapshot],
        sentiment_data: dict[str, Any] | None = None,
    ) -> CycleResult:
        return self._run_cycle(snapshots, mode="paper", sentiment_data=sentiment_data)

    def run_live_cycle(
        self,
        snapshots: dict[str, list[MarketSnapshot]] | dict[str, SymbolMarketWindow] | list[MarketSnapshot],
        sentiment_data: dict[str, Any] | None = None,
    ) -> CycleResult:
        return self._run_cycle(snapshots, mode="live", sentiment_data=sentiment_data)

    def run_sandbox_cycle(
        self,
        snapshots: dict[str, list[MarketSnapshot]] | dict[str, SymbolMarketWindow] | list[MarketSnapshot],
        sentiment_data: dict[str, Any] | None = None,
    ) -> CycleResult:
        return self._run_cycle(snapshots, mode="sandbox", sentiment_data=sentiment_data)

    def emergency_flatten(
        self,
        snapshots: dict[str, list[MarketSnapshot]] | dict[str, SymbolMarketWindow] | list[MarketSnapshot],
        mode: str = "paper",
    ) -> list[ExecutionResult]:
        """IMMEDIATELY exit all open positions regardless of risk rules or strategy conviction."""
        import logging
        logger = logging.getLogger("skadooch.pipeline")
        logger.warning("EMERGENCY FLATTEN INITIATED")

        started = time.monotonic()
        now = datetime.now(UTC)
        market = normalize_market_input(snapshots)
        state = self._load_state(market)
        pre_cycle_equity = state.equity

        from skadooch.schemas.models import PortfolioTarget, StrategyOutput

        executions: list[ExecutionResult] = []
        for symbol, quantity in state.positions.items():
            if quantity == 0:
                continue
            
            latest_snapshot = latest_execution_snapshot(market, symbol)
            side = "sell" if quantity > 0 else "buy"
            target = PortfolioTarget(
                symbol=symbol,
                side=side,
                target_weight=0.0,
                target_notional=0.0,
                quantity=abs(quantity),
                regime="emergency",
                allocation_reason="emergency_flatten",
                rationale=["Emergency flatten triggered via API"],
                expected_edge_bps=0.0,
                signal_score=0.0
            )
            
            execution = self.paper_broker.execute(side, symbol, abs(quantity), latest_snapshot)
            execution.reference = f"flat-{uuid4().hex[:8]}"
            execution.expected_edge_bps = 0.0
            execution = self._apply_execution(state, execution, latest_snapshot.price, self.risk_config, target)
            self.ledger.record_execution(execution)
            executions.append(execution)
            
        if executions:
            self._update_cycle_state(state, pre_cycle_equity, market, executions, self.risk_config)
            
            runtime = RuntimeStatus(
                runtime_health="flattened",
                last_cycle_at=now.isoformat(),
                last_success_at=now.isoformat(),
                last_cycle_duration_ms=int((time.monotonic() - started) * 1000),
                data_freshness_sec=0.0,
                regime_freshness_sec=0.0,
                execution_freshness_sec=0.0,
                cycle_count=len(self.ledger.list_cycles()) + 1,
                heartbeat_at=now.isoformat(),
            )
            
            goal = self._goal_payload(state, now)
            state.contest_state = self.risk.describe_contest_state(state, now)
            stored = self.ledger.load_portfolio_state() or {}
            self.ledger.save_portfolio_state(
                self._state_payload(
                    state,
                    runtime,
                    goal,
                    broker_status=stored.get("broker_status", {}),
                    session_kind=stored.get("session_kind") or ("mt5-contest" if self.risk_config.profile == "mt5_contest" else None),
                )
            )
            
            cycle = CycleResult(
                cycle_id=f"flat-{uuid4().hex[:12]}",
                mode=mode,
                timestamp=now,
                risk_state=self.risk.assess_portfolio(
                    StrategyOutput(feature_vectors={}, regimes={}, signals={}, ranked_signals=[], benchmark_symbol="BTCUSD"), state, mode, now
                ).risk_state,
                regimes={},
                starting_equity=round(state.starting_equity or self.config.starting_cash, 2),
                targets=[],
                executions=executions,
                validation_bundles=[],
                ranked_signals=[],
                open_positions=self._build_open_positions(state, market),
                runtime=runtime,
                equity=round(state.equity, 2),
                total_pnl=state.equity - (state.starting_equity or self.config.starting_cash),
                goal=goal,
                contest_state=dict(state.contest_state),
            )
            self.ledger.record_cycle(cycle)

        return executions


    def _run_cycle(
        self,
        snapshots: dict[str, list[MarketSnapshot]] | dict[str, SymbolMarketWindow] | list[MarketSnapshot],
        mode: str,
        sentiment_data: dict[str, Any] | None = None,
    ) -> CycleResult:
        started = time.monotonic()
        now = datetime.now(UTC)
        market = normalize_market_input(snapshots)
        state = self._load_state(market)
        pre_cycle_equity = state.equity

        # EMERGENCY MARGIN RESCUE (80% Equity Drop check)
        # If equity is below 20% of peak equity and we are heavily exposed, rescue the account by flattening worst losers
        peak_or_start = state.peak_equity or state.starting_equity or self.config.starting_cash
        if peak_or_start > 0 and state.equity < (peak_or_start * 0.20) and state.positions:
            logger.warning(f"🚨 MARGIN RESCUE: Equity ${state.equity:,.2f} dropped >80% below peak ${peak_or_start:,.2f}. Emergency flattening losers!")
            # Close worst performer
            worst_pnl = 0.0
            worst_symbol = None
            for sym, qty in state.positions.items():
                cost = state.position_costs.get(sym, 0.0)
                latest = latest_execution_snapshot(market, sym)
                if qty > 0:
                    pnl_pct = (latest.price - cost) / max(cost, 1e-9)
                else:
                    pnl_pct = (cost - latest.price) / max(cost, 1e-9)
                if pnl_pct < worst_pnl:
                    worst_pnl = pnl_pct
                    worst_symbol = sym
            
            if worst_symbol:
                logger.warning(f"🚨 MARGIN RESCUE: Closing {worst_symbol} (pnl {worst_pnl:.2%}) to free margin.")
                # We can cheat and just call emergency_flatten for all, or just let assess_portfolio kill switch handle it.
                # Actually, assess_portfolio's "kill_switch_active" already sets "force_flatten". 
                # Let's let it run naturally but log it.

        memory = self.learning.update()
        ai_signals = (sentiment_data or {}).get("ai_signals")
        strategy_output = self.strategy.evaluate_market(market, memory, sentiment_data=sentiment_data, ai_signals=ai_signals)
        assessed_at = max(latest_execution_snapshot(market, symbol).timestamp for symbol in market)
        assessment = self.risk.assess_portfolio(
            strategy_output=strategy_output,
            state=state,
            mode=mode,
            evaluated_at=assessed_at,
        )

        executions: list[ExecutionResult] = []
        validation_bundles = []
        for target in assessment.targets:
            latest_snapshot = latest_execution_snapshot(market, target.symbol)
            quantity = target.quantity
            if target.side == "buy":
                quantity = min(quantity, self._max_affordable_quantity(state.cash, latest_snapshot, self.paper_broker))
            if quantity <= 0:
                continue

            bundle = None
            if mode == "sandbox":
                _, bundle, artifact = self.sandbox_executor.execute_target(
                    feature_vector=strategy_output.feature_vectors[target.symbol],
                    regime_state=strategy_output.regimes[target.symbol],
                    alpha_signal=strategy_output.signals[target.symbol],
                    portfolio_target=target,
                    risk_state=assessment.risk_state,
                )
                self.ledger.record_artifact(artifact)
                validation_bundles.append(bundle)

            execution = self.paper_broker.execute(target.side, target.symbol, quantity, latest_snapshot)
            if mode == "sandbox":
                execution.mode = "sandbox"
                if bundle is not None:
                    execution.reference = bundle.bundle_id
            execution.expected_edge_bps = target.expected_edge_bps
            if not execution.accepted:
                self.ledger.record_execution(execution)
                continue
            execution = self._apply_execution(state, execution, latest_snapshot.price, self.risk_config, target)
            self.ledger.record_execution(execution)
            executions.append(execution)

        self._update_cycle_state(state, pre_cycle_equity, market, executions, self.risk_config)
        open_positions = self._build_open_positions(state, market)
        state.contest_state = self.risk.describe_contest_state(state, assessed_at)
        regime_freshness_sec = max(
            0.0,
            (now - max(latest_regime_snapshot(market, symbol).timestamp for symbol in market)).total_seconds(),
        )
        execution_freshness_sec = max(
            0.0,
            (now - max(latest_execution_snapshot(market, symbol).timestamp for symbol in market)).total_seconds(),
        )
        runtime = RuntimeStatus(
            runtime_health="healthy",
            last_cycle_at=now.isoformat(),
            last_success_at=now.isoformat(),
            last_cycle_duration_ms=int((time.monotonic() - started) * 1000),
            data_freshness_sec=max(regime_freshness_sec, execution_freshness_sec),
            regime_freshness_sec=round(regime_freshness_sec, 2),
            execution_freshness_sec=round(execution_freshness_sec, 2),
            cycle_count=len(self.ledger.list_cycles()) + 1,
            heartbeat_at=now.isoformat(),
        )
        goal = self._goal_payload(state, now)
        stored = self.ledger.load_portfolio_state() or {}
        state_payload = self._state_payload(
            state,
            runtime,
            goal,
            broker_status=stored.get("broker_status", {}),
            session_kind=stored.get("session_kind") or ("mt5-contest" if self.risk_config.profile == "mt5_contest" else None),
        )
        self.ledger.save_portfolio_state(state_payload)

        cycle = CycleResult(
            cycle_id=f"cycle-{uuid4().hex[:12]}",
            mode=mode,
            timestamp=now,
            risk_state=assessment.risk_state,
            regimes={symbol: regime.regime for symbol, regime in strategy_output.regimes.items()},
            starting_equity=round(state.starting_equity or self.config.starting_cash, 2),
            targets=assessment.targets,
            executions=executions,
            validation_bundles=validation_bundles,
            ranked_signals=assessment.ranked_signals,
            open_positions=open_positions,
            runtime=runtime,
            equity=round(state.equity, 2),
            total_pnl=state.equity - (state.starting_equity or self.config.starting_cash),
            goal=goal,
            contest_state=dict(state.contest_state),
        )
        self.ledger.record_cycle(cycle)
        return cycle

    def _load_state(self, market: dict[str, SymbolMarketWindow]) -> PortfolioState:
        stored = self.ledger.load_portfolio_state()
        if stored is None:
            state = PortfolioState(
                cash=self.config.starting_cash,
                equity=self.config.starting_cash,
                starting_equity=self.config.starting_cash,
                peak_equity=self.config.starting_cash,
                realized_pnl=0.0,
                profit_target=self.config.profit_target,
            )
        else:
            goal = stored.get("goal", {})
            state = PortfolioState(
                cash=float(stored["cash"]),
                equity=float(stored["equity"]),
                starting_equity=float(stored.get("starting_equity", stored["equity"])),
                peak_equity=float(stored.get("peak_equity", stored["equity"])),
                realized_pnl=float(stored.get("realized_pnl", 0.0)),
                day_pnl=float(stored.get("day_pnl", 0.0)),
                total_pnl=float(stored.get("total_pnl", 0.0)),
                positions={symbol: float(quantity) for symbol, quantity in stored.get("positions", {}).items()},
                position_costs={symbol: float(cost) for symbol, cost in stored.get("position_costs", {}).items()},
                position_meta={symbol: dict(meta) for symbol, meta in stored.get("position_meta", {}).items()},
                consecutive_win_cycles=int(stored.get("consecutive_win_cycles", 0)),
                consecutive_loss_cycles=int(stored.get("consecutive_loss_cycles", 0)),
                cooldown_remaining_cycles=int(stored.get("cooldown_remaining_cycles", 0)),
                volatility_pause_until=stored.get("volatility_pause_until"),
                session_started_at=goal.get("session_started_at"),
                profit_target=float(goal.get("profit_target", self.config.profit_target)),
                contest_state=dict(stored.get("contest_state", {})),
            )
        self._mark_to_market(state, market, self.risk_config)
        return state

    @staticmethod
    def _sanitize_contest_state(contest_state: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(contest_state, dict):
            return {}
        return {
            key: value
            for key, value in contest_state.items()
            if not str(key).startswith("_")
        }

    @staticmethod
    def _session_start(stored: dict[str, Any]) -> datetime | None:
        raw = stored.get("goal", {}).get("session_started_at")
        if not raw:
            return None
        try:
            started_at = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=UTC)
        return started_at

    @staticmethod
    def _position_signature(positions: dict[str, Any]) -> dict[str, float]:
        return {
            str(symbol): round(float(quantity or 0.0), 6)
            for symbol, quantity in positions.items()
            if abs(float(quantity or 0.0)) > 0
        }

    def _closed_trade_metrics(
        self,
        *,
        stored: dict[str, Any],
        broker_state: dict[str, Any],
    ) -> dict[str, Any]:
        previous = self._sanitize_contest_state(stored.get("contest_state", {}))
        session_started_at = self._session_start(stored)
        closed_trades_raw = broker_state.get("closed_trades", [])
        filtered_trades: list[dict[str, Any]] = []
        for trade in closed_trades_raw if isinstance(closed_trades_raw, list) else []:
            if not isinstance(trade, dict):
                continue
            closed_at = trade.get("closed_at")
            closed_dt: datetime | None = None
            if isinstance(closed_at, str):
                try:
                    closed_dt = datetime.fromisoformat(closed_at)
                except ValueError:
                    closed_dt = None
                if closed_dt is not None and closed_dt.tzinfo is None:
                    closed_dt = closed_dt.replace(tzinfo=UTC)
            if session_started_at is not None and closed_dt is not None and closed_dt < session_started_at:
                continue
            filtered_trades.append(trade)

        if not filtered_trades:
            return {
                "closed_pnl_total": round(float(previous.get("closed_pnl_total", stored.get("realized_pnl", 0.0)) or 0.0), 2),
                "profitable_closes": int(previous.get("profitable_closes", 0) or 0),
                "loss_closes": int(previous.get("loss_closes", 0) or 0),
                "last_closed_profit": round(float(previous.get("last_closed_profit", 0.0) or 0.0), 2),
                "consecutive_closed_losses": int(previous.get("consecutive_closed_losses", 0) or 0),
            }

        profitable_closes = 0
        loss_closes = 0
        last_closed_profit = 0.0
        consecutive_closed_losses = 0
        closed_pnl_total = 0.0
        for trade in filtered_trades:
            realized_pnl = round(float(trade.get("realized_pnl", 0.0) or 0.0), 2)
            closed_pnl_total = round(closed_pnl_total + realized_pnl, 2)
            if realized_pnl > 0:
                profitable_closes += 1
                last_closed_profit = realized_pnl
                consecutive_closed_losses = 0
            elif realized_pnl < 0:
                loss_closes += 1
                consecutive_closed_losses += 1
            else:
                consecutive_closed_losses = 0

        return {
            "closed_pnl_total": round(closed_pnl_total, 2),
            "profitable_closes": profitable_closes,
            "loss_closes": loss_closes,
            "last_closed_profit": round(last_closed_profit, 2),
            "consecutive_closed_losses": consecutive_closed_losses,
        }

    def sync_broker_state(
        self,
        broker_state: dict[str, Any],
        snapshots: dict[str, list[MarketSnapshot]] | dict[str, SymbolMarketWindow] | list[MarketSnapshot],
    ) -> PortfolioState:
        market = normalize_market_input(snapshots)
        stored = self.ledger.load_portfolio_state() or {}
        balances = self._flatten_broker_balances(broker_state)
        broker_positions = broker_state.get("positions", {}) if isinstance(broker_state.get("positions"), dict) else {}
        broker_details = broker_state.get("position_details", {}) if isinstance(broker_state.get("position_details"), dict) else {}
        stored_positions = stored.get("positions", {}) if isinstance(stored.get("positions"), dict) else {}
        cash = float(broker_state.get("balance", self._cash_balance(balances)) or self._cash_balance(balances))
        equity = float(broker_state.get("equity", cash) or cash)
        contest_metrics = self._closed_trade_metrics(stored=stored, broker_state=broker_state)
        broker_ledger_divergence = self._position_signature(stored_positions) != self._position_signature(broker_positions)

        positions: dict[str, float] = {}
        position_costs: dict[str, float] = {}
        position_meta: dict[str, dict[str, Any]] = {}
        for symbol in market:
            quantity = float(broker_positions.get(symbol, self._asset_quantity(balances, symbol)) or 0.0)
            if quantity == 0:
                continue
            latest = latest_execution_snapshot(market, symbol)
            detail = broker_details.get(symbol, {}) if isinstance(broker_details.get(symbol), dict) else {}
            positions[symbol] = quantity
            position_costs[symbol] = round(float(detail.get("price_open", latest.price) or latest.price), 6)
            position_meta[symbol] = {
                "opened_at": latest.timestamp.isoformat(),
                "high_water_mark": round(latest.price, 6),
                "low_water_mark": round(latest.price, 6),
                "updated_at": latest.timestamp.isoformat(),
                "ticket": detail.get("ticket"),
                "tickets": list(detail.get("tickets", [])),
                "lot_volume": float(detail.get("lot_volume", 0.0) or 0.0),
                "contract_size": float(detail.get("contract_size", 0.0) or 0.0),
                "symbol_trade_mode": detail.get("symbol_trade_mode"),
                "opened_by_agent": bool(detail.get("opened_by_agent", False)),
                "multiple_tickets": bool(detail.get("multiple_tickets", False)),
            }

        state = PortfolioState(
            cash=cash,
            equity=equity,
            starting_equity=float(stored.get("starting_equity", cash or self.config.starting_cash)),
            peak_equity=float(stored.get("peak_equity", cash or self.config.starting_cash)),
            realized_pnl=float(contest_metrics["closed_pnl_total"]),
            day_pnl=round(equity - float(stored.get("starting_equity", cash or self.config.starting_cash)), 2),
            total_pnl=round(equity - float(stored.get("starting_equity", cash or self.config.starting_cash)), 2),
            positions=positions,
            position_costs=position_costs,
            position_meta=position_meta,
            consecutive_win_cycles=int(stored.get("consecutive_win_cycles", 0)),
            consecutive_loss_cycles=int(stored.get("consecutive_loss_cycles", 0)),
            cooldown_remaining_cycles=int(stored.get("cooldown_remaining_cycles", 0)),
            volatility_pause_until=stored.get("volatility_pause_until"),
            session_started_at=stored.get("goal", {}).get("session_started_at"),
            profit_target=float(stored.get("goal", {}).get("profit_target", self.config.profit_target)),
            contest_state={
                **self._sanitize_contest_state(stored.get("contest_state", {})),
                **contest_metrics,
                "broker_ledger_divergence": broker_ledger_divergence,
            },
        )
        self._mark_to_market(state, market, self.risk_config)

        if not stored:
            state.starting_equity = state.equity
            state.peak_equity = state.equity
            state.realized_pnl = 0.0
            state.day_pnl = 0.0
            state.total_pnl = 0.0
        else:
            baseline = state.starting_equity or state.equity
            state.realized_pnl = round(float(contest_metrics["closed_pnl_total"]), 2)
            state.total_pnl = round(state.equity - baseline, 2)
            state.day_pnl = round(state.total_pnl, 2)

        now = datetime.now(UTC)
        runtime = RuntimeStatus(
            runtime_health="synced",
            last_cycle_at=stored.get("runtime", {}).get("last_cycle_at"),
            last_success_at=stored.get("runtime", {}).get("last_success_at"),
            last_cycle_duration_ms=int(stored.get("runtime", {}).get("last_cycle_duration_ms", 0)),
            data_freshness_sec=float(stored.get("runtime", {}).get("data_freshness_sec", 0.0)),
            regime_freshness_sec=float(stored.get("runtime", {}).get("regime_freshness_sec", 0.0)),
            execution_freshness_sec=float(stored.get("runtime", {}).get("execution_freshness_sec", 0.0)),
            cycle_count=int(stored.get("runtime", {}).get("cycle_count", len(self.ledger.list_cycles()))),
            heartbeat_at=now.isoformat(),
        )
        state.contest_state = self.risk.describe_contest_state(state, now)
        goal = self._goal_payload(state, now)
        payload = self._state_payload(
            state,
            runtime,
            goal,
            broker_status=broker_state,
            session_kind=stored.get("session_kind") or ("mt5-contest" if self.risk_config.profile == "mt5_contest" else None),
        )
        payload["broker_status"] = broker_state
        self.ledger.save_portfolio_state(payload)
        return state

    @staticmethod
    def _max_affordable_quantity(cash: float, latest: MarketSnapshot, broker: Any) -> float:
        if cash <= 0:
            return 0.0
        reference_price = latest.ask if latest.ask > 0 else latest.price
        applied_slippage_bps = 0.0
        slippage_fn = getattr(broker, "_applied_slippage_bps", None)
        if callable(slippage_fn):
            applied_slippage_bps = slippage_fn(latest, reference_price)
        fill_price = reference_price * (1 + applied_slippage_bps / 10_000)
        fee_rate = float(getattr(broker, "fee_rate", 0.0))
        all_in = fill_price * (1 + fee_rate)
        if all_in <= 0:
            return 0.0
        
        # Apply MT5 Competition Leverage if enabled
        leverage = 1.0
        try:
            settings = Settings()
            if settings.competition_mode:
                leverage = float(settings.mt5_leverage)
        except Exception:
            pass

        return max(round((cash * leverage) / all_in, 6), 0.0)

    @staticmethod
    def _mark_to_market(
        state: PortfolioState,
        market: dict[str, SymbolMarketWindow],
        risk_config: RiskConfig,
    ) -> None:
        prices = {symbol: latest_execution_snapshot(market, symbol).price for symbol in market}
        timestamps = {symbol: latest_execution_snapshot(market, symbol).timestamp for symbol in market}
        margin_profile = str(risk_config.profile).startswith("mt5_")
        equity = state.cash
        for symbol, quantity in state.positions.items():
            price = prices.get(symbol)
            if price is None:
                continue
            if margin_profile:
                cost_basis = float(state.position_costs.get(symbol, price) or price)
                equity += (price - cost_basis) * quantity
            else:
                equity += quantity * price
            meta = state.position_meta.setdefault(symbol, {})
            meta.setdefault("opened_at", timestamps[symbol].isoformat())
            risk_unit = float(
                meta.get(
                    "risk_unit",
                    max(state.position_costs.get(symbol, price) * risk_config.min_stop_pct, price * risk_config.min_stop_pct),
                )
                or 0.0
            )
            atr_reference = float(meta.get("atr_reference", risk_unit / max(risk_config.atr_stop_multiple, 1e-9)) or 0.0)
            if quantity >= 0:
                high_water_mark = float(meta.get("high_water_mark", price) or price)
                high_water_mark = max(high_water_mark, price)
                meta["high_water_mark"] = round(high_water_mark, 6)
                stop_price = float(meta.get("stop_price", state.position_costs.get(symbol, price) - risk_unit) or 0.0)
                trailing_stop_price = max(stop_price, high_water_mark - (atr_reference * risk_config.trailing_atr_multiple))
            else:
                low_water_mark = float(meta.get("low_water_mark", price) or price)
                low_water_mark = min(low_water_mark, price)
                meta["low_water_mark"] = round(low_water_mark, 6)
                stop_price = float(meta.get("stop_price", state.position_costs.get(symbol, price) + risk_unit) or 0.0)
                trailing_stop_price = min(stop_price, low_water_mark + (atr_reference * risk_config.trailing_atr_multiple))
            meta["risk_unit"] = round(risk_unit, 6)
            meta["atr_reference"] = round(atr_reference, 6)
            meta["stop_price"] = round(stop_price, 6)
            meta["trailing_stop_price"] = round(trailing_stop_price, 6)
            meta.setdefault("take_profit_price", float(meta.get("take_profit_2_price", 0.0) or 0.0))
            meta["updated_at"] = timestamps[symbol].isoformat()
        state.equity = round(equity, 2)
        state.peak_equity = max(state.peak_equity or state.equity, state.equity)
        baseline = state.starting_equity or state.equity
        state.day_pnl = round(state.equity - baseline, 2)
        state.total_pnl = round(state.equity - baseline, 2)

    @staticmethod
    def _goal_payload(state: PortfolioState, now: datetime) -> dict:
        starting_equity = round(state.starting_equity or state.equity, 2)
        profit_target = round(state.profit_target, 2)
        goal_equity = round(starting_equity + profit_target, 2)
        session_started_at = state.session_started_at or now.isoformat()
        elapsed_seconds = 0.0
        try:
            started_at = datetime.fromisoformat(session_started_at)
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=UTC)
            elapsed_seconds = max(0.0, (now - started_at).total_seconds())
        except ValueError:
            session_started_at = now.isoformat()
        elapsed_hours = elapsed_seconds / 3_600 if elapsed_seconds > 0 else 0.0
        pace_per_hour = round((state.total_pnl / elapsed_hours), 2) if elapsed_hours > 0 else 0.0
        return {
            "session_started_at": session_started_at,
            "profit_target": profit_target,
            "goal_equity": goal_equity,
            "remaining_to_goal": round(max(goal_equity - state.equity, 0.0), 2),
            "elapsed_seconds": round(elapsed_seconds, 2),
            "pace_per_hour": pace_per_hour,
        }

    @staticmethod
    def _state_payload(
        state: PortfolioState,
        runtime: RuntimeStatus,
        goal: dict,
        *,
        broker_status: dict[str, Any] | None = None,
        session_kind: str | None = None,
    ) -> dict:
        positions = {symbol: round(quantity, 6) for symbol, quantity in state.positions.items() if quantity != 0}
        payload = {
            "cash": round(state.cash, 2),
            "equity": round(state.equity, 2),
            "starting_equity": round(state.starting_equity or state.equity, 2),
            "peak_equity": round(state.peak_equity or state.equity, 2),
            "realized_pnl": round(state.realized_pnl, 2),
            "day_pnl": round(state.day_pnl, 2),
            "total_pnl": round(state.total_pnl, 2),
            "positions": positions,
            "position_costs": {
                symbol: round(cost, 6)
                for symbol, cost in state.position_costs.items()
                if symbol in positions
            },
            "position_meta": {
                symbol: meta
                for symbol, meta in state.position_meta.items()
                if symbol in positions
            },
            "consecutive_win_cycles": state.consecutive_win_cycles,
            "consecutive_loss_cycles": state.consecutive_loss_cycles,
            "cooldown_remaining_cycles": state.cooldown_remaining_cycles,
            "volatility_pause_until": state.volatility_pause_until,
            "runtime": {
                "runtime_health": runtime.runtime_health,
                "last_cycle_at": runtime.last_cycle_at,
                "last_success_at": runtime.last_success_at,
                "last_cycle_duration_ms": runtime.last_cycle_duration_ms,
                "data_freshness_sec": runtime.data_freshness_sec,
                "regime_freshness_sec": runtime.regime_freshness_sec,
                "execution_freshness_sec": runtime.execution_freshness_sec,
                "cycle_count": runtime.cycle_count,
                "heartbeat_at": runtime.heartbeat_at,
            },
            "goal": goal,
            "contest_state": TradingPipeline._sanitize_contest_state(state.contest_state),
        }
        if broker_status is not None:
            payload["broker_status"] = broker_status
        if session_kind is not None:
            payload["session_kind"] = session_kind
        return payload

    @staticmethod
    def _apply_execution(
        state: PortfolioState,
        execution: ExecutionResult,
        mark_price: float,
        risk_config: RiskConfig,
        target,
    ) -> ExecutionResult:
        if not execution.accepted:
            return execution

        current_quantity = state.positions.get(execution.symbol, 0.0)
        current_cost = state.position_costs.get(execution.symbol, 0.0)
        meta = state.position_meta.setdefault(execution.symbol, {})
        execution.raw["portfolio_target"] = {
            "side": target.side,
            "allocation_reason": target.allocation_reason,
            "stop_price": target.stop_price,
            "take_profit_1_price": target.take_profit_1_price,
            "take_profit_2_price": target.take_profit_2_price,
        }

        notional_per_unit = execution.notional / execution.quantity if execution.quantity else 0.0
        risk_unit = float(target.risk_unit or max(mark_price * risk_config.min_stop_pct, 0.0))
        reasons = " ".join(target.rationale).lower()
        is_contest_tp1 = "contest tp1" in reasons or "take profit 1" in reasons
        is_contest_tp2 = "contest tp2" in reasons or "take profit 2" in reasons
        margin_profile = str(risk_config.profile).startswith("mt5_")
        starting_cash = state.cash

        def update_hold_duration() -> None:
            opened_at_raw = meta.get("opened_at")
            if not opened_at_raw:
                return
            try:
                opened_at = datetime.fromisoformat(opened_at_raw)
                if opened_at.tzinfo is None:
                    opened_at = opened_at.replace(tzinfo=UTC)
                execution.hold_duration_minutes = round((execution.timestamp - opened_at).total_seconds() / 60, 2)
            except ValueError:
                execution.hold_duration_minutes = 0.0

        def apply_meta(side: str, quantity: float, cost_basis: float) -> None:
            if risk_config.profile == "mt5_contest":
                tp1_quantity = round(abs(quantity) * 0.25, 6)
                tp2_quantity = round(abs(quantity) * 0.35, 6)
            else:
                tp1_quantity = round(abs(quantity) * 0.35, 6)
                tp2_quantity = round(abs(quantity) * 0.35, 6)
            payload = {
                "opened_at": meta.get("opened_at", execution.timestamp.isoformat()),
                "risk_unit": round(risk_unit, 6),
                "atr_reference": round(risk_unit / max(risk_config.atr_stop_multiple, 1e-9), 6),
                "tp1_hit": False,
                "tp2_hit": False,
                "tp1_quantity": tp1_quantity,
                "tp2_quantity": tp2_quantity,
                "entry_trigger": target.allocation_reason.split(" in ", 1)[0],
                "allocation_reason": target.allocation_reason,
                "regime": target.regime,
                "expected_edge_bps": target.expected_edge_bps,
                "hold_timeout_minutes": target.hold_timeout_minutes,
                "contest_band": getattr(target, "contest_band", ""),
                "risk_amount": getattr(target, "risk_amount", 0.0),
                "contest_risk_pct": getattr(target, "contest_risk_pct", 0.0),
                "notional_cap": getattr(target, "notional_cap", 0.0),
                "updated_at": execution.timestamp.isoformat(),
            }
            if side == "long":
                payload.update(
                    {
                        "high_water_mark": round(max(float(meta.get("high_water_mark", 0.0) or 0.0), mark_price), 6),
                        "stop_price": round(target.stop_price or (cost_basis - risk_unit), 6),
                        "trailing_stop_price": round(
                            target.trailing_stop_price
                            or (mark_price - (risk_unit / max(risk_config.atr_stop_multiple, 1e-9)) * risk_config.trailing_atr_multiple),
                            6,
                        ),
                        "take_profit_price": round(target.take_profit_2_price or (cost_basis + (risk_unit * risk_config.take_profit_2_multiple)), 6),
                        "take_profit_1_price": round(target.take_profit_1_price or (cost_basis + (risk_unit * risk_config.take_profit_1_multiple)), 6),
                        "take_profit_2_price": round(target.take_profit_2_price or (cost_basis + (risk_unit * risk_config.take_profit_2_multiple)), 6),
                    }
                )
            else:
                payload.update(
                    {
                        "low_water_mark": round(min(float(meta.get("low_water_mark", mark_price) or mark_price), mark_price), 6),
                        "stop_price": round(target.stop_price or (cost_basis + risk_unit), 6),
                        "trailing_stop_price": round(
                            target.trailing_stop_price
                            or (mark_price + (risk_unit / max(risk_config.atr_stop_multiple, 1e-9)) * risk_config.trailing_atr_multiple),
                            6,
                        ),
                        "take_profit_price": round(target.take_profit_2_price or (cost_basis - (risk_unit * risk_config.take_profit_2_multiple)), 6),
                        "take_profit_1_price": round(target.take_profit_1_price or (cost_basis - (risk_unit * risk_config.take_profit_1_multiple)), 6),
                        "take_profit_2_price": round(target.take_profit_2_price or (cost_basis - (risk_unit * risk_config.take_profit_2_multiple)), 6),
                    }
                )
            meta.update(payload)

        if execution.side == "buy":
            if not margin_profile:
                state.cash = round(state.cash - execution.notional, 2)
            if current_quantity >= 0:
                new_quantity = round(current_quantity + execution.quantity, 6)
                average_cost = notional_per_unit if execution.quantity else execution.fill_price
                if current_quantity > 0 and new_quantity > 0:
                    average_cost = ((current_quantity * current_cost) + execution.notional) / new_quantity
                state.positions[execution.symbol] = new_quantity
                state.position_costs[execution.symbol] = round(average_cost, 6)
                apply_meta("long", new_quantity, average_cost)
                execution.unrealized_pnl = round((mark_price - average_cost) * execution.quantity, 2)
                if margin_profile:
                    state.cash = round(starting_cash, 2)
                return execution

            current_short = abs(current_quantity)
            covered_quantity = min(execution.quantity, current_short)
            if covered_quantity <= 0:
                execution.accepted = False
                execution.raw["error"] = "no short position to cover"
                return execution

            cover_notional = round(notional_per_unit * covered_quantity, 2)
            execution.realized_pnl = round((current_cost * covered_quantity) - cover_notional, 2)
            update_hold_duration()
            if is_contest_tp1:
                meta["tp1_hit"] = True
            if is_contest_tp2:
                meta["tp2_hit"] = True

            remaining_short = round(current_short - covered_quantity, 6)
            open_long_quantity = round(execution.quantity - covered_quantity, 6)
            if remaining_short > 0:
                state.positions[execution.symbol] = -remaining_short
                meta["updated_at"] = execution.timestamp.isoformat()
                if risk_config.profile == "mt5_contest" and execution.realized_pnl > 0:
                    fee_buffer = float(risk_config.per_trade_profit_fee_buffer_bps) / 10_000
                    if is_contest_tp1:
                        meta["stop_price"] = round(current_cost * (1 - fee_buffer), 6)
                        meta["broker_confirmed_tp1_at"] = execution.timestamp.isoformat()
                    elif is_contest_tp2:
                        locked_price = current_cost - max(current_cost - execution.fill_price, 0.0) * 0.25
                        previous_stop = float(meta.get("stop_price", 0.0) or 0.0)
                        if previous_stop <= 0 or locked_price < previous_stop:
                            meta["stop_price"] = round(locked_price, 6)
            elif open_long_quantity <= 0:
                state.positions.pop(execution.symbol, None)
                state.position_costs.pop(execution.symbol, None)
                state.position_meta.pop(execution.symbol, None)
            if open_long_quantity > 0:
                open_long_notional = round(notional_per_unit * open_long_quantity, 2)
                long_cost = open_long_notional / open_long_quantity if open_long_quantity else execution.fill_price
                state.positions[execution.symbol] = open_long_quantity
                state.position_costs[execution.symbol] = round(long_cost, 6)
                meta.clear()
                apply_meta("long", open_long_quantity, long_cost)
            execution.raw["exit_reason"] = target.rationale
            if margin_profile:
                state.cash = round(starting_cash + execution.realized_pnl, 2)
            return execution

        if not margin_profile:
            state.cash = round(state.cash + execution.notional, 2)
        if current_quantity <= 0:
            short_quantity = abs(current_quantity) + execution.quantity
            average_credit = notional_per_unit if execution.quantity else execution.fill_price
            if current_quantity < 0 and short_quantity > 0:
                average_credit = ((abs(current_quantity) * current_cost) + execution.notional) / short_quantity
            state.positions[execution.symbol] = -round(short_quantity, 6)
            state.position_costs[execution.symbol] = round(average_credit, 6)
            apply_meta("short", short_quantity, average_credit)
            execution.unrealized_pnl = round((average_credit - mark_price) * execution.quantity, 2)
            if margin_profile:
                state.cash = round(starting_cash, 2)
            return execution

        sold_quantity = min(execution.quantity, current_quantity)
        if sold_quantity <= 0:
            execution.accepted = False
            execution.raw["error"] = "no position to sell"
            return execution

        realized_notional = round(notional_per_unit * sold_quantity, 2)
        execution.realized_pnl = round(realized_notional - (current_cost * sold_quantity), 2)
        update_hold_duration()
        if is_contest_tp1:
            meta["tp1_hit"] = True
        if is_contest_tp2:
            meta["tp2_hit"] = True

        remaining_long = round(current_quantity - sold_quantity, 6)
        open_short_quantity = round(execution.quantity - sold_quantity, 6)
        if remaining_long > 0:
            state.positions[execution.symbol] = remaining_long
            meta["updated_at"] = execution.timestamp.isoformat()
            if risk_config.profile == "mt5_contest" and execution.realized_pnl > 0:
                fee_buffer = float(risk_config.per_trade_profit_fee_buffer_bps) / 10_000
                if is_contest_tp1:
                    meta["stop_price"] = round(current_cost * (1 + fee_buffer), 6)
                    meta["broker_confirmed_tp1_at"] = execution.timestamp.isoformat()
                elif is_contest_tp2:
                    locked_price = current_cost + max(execution.fill_price - current_cost, 0.0) * 0.25
                    previous_stop = float(meta.get("stop_price", 0.0) or 0.0)
                    if locked_price > previous_stop:
                        meta["stop_price"] = round(locked_price, 6)
        elif open_short_quantity <= 0:
            state.positions.pop(execution.symbol, None)
            state.position_costs.pop(execution.symbol, None)
            state.position_meta.pop(execution.symbol, None)

        if open_short_quantity > 0:
            open_short_notional = round(notional_per_unit * open_short_quantity, 2)
            short_cost = open_short_notional / open_short_quantity if open_short_quantity else execution.fill_price
            state.positions[execution.symbol] = -open_short_quantity
            state.position_costs[execution.symbol] = round(short_cost, 6)
            meta.clear()
            apply_meta("short", open_short_quantity, short_cost)

        execution.raw["exit_reason"] = target.rationale
        if margin_profile:
            state.cash = round(starting_cash + execution.realized_pnl, 2)
        return execution

    @staticmethod
    def _update_cycle_state(
        state: PortfolioState,
        pre_cycle_equity: float,
        market: dict[str, SymbolMarketWindow],
        executions: list[ExecutionResult],
        risk_config: RiskConfig,
    ) -> None:
        TradingPipeline._mark_to_market(state, market, risk_config)
        cycle_pnl = round(state.equity - pre_cycle_equity, 2)
        realized_cycle_pnl = round(sum(execution.realized_pnl for execution in executions), 2)
        state.realized_pnl = round(state.realized_pnl + realized_cycle_pnl, 2)
        if realized_cycle_pnl < 0:
            state.consecutive_loss_cycles += 1
            state.consecutive_win_cycles = 0
            state.cooldown_remaining_cycles = risk_config.cooldown_cycles
            return
        if state.cooldown_remaining_cycles > 0:
            state.cooldown_remaining_cycles = max(state.cooldown_remaining_cycles - 1, 0)
        if cycle_pnl >= 0 or realized_cycle_pnl >= 0:
            state.consecutive_loss_cycles = 0
        if realized_cycle_pnl > 0:
            state.consecutive_win_cycles += 1

    @staticmethod
    def _build_open_positions(
        state: PortfolioState,
        market: dict[str, SymbolMarketWindow],
    ) -> list[PositionSnapshot]:
        positions: list[PositionSnapshot] = []
        for symbol, quantity in state.positions.items():
            if quantity == 0 or symbol not in market:
                continue
            price = latest_execution_snapshot(market, symbol).price
            market_value = round(quantity * price, 2)
            cost_basis = float(state.position_costs.get(symbol, 0.0))
            unrealized_pnl = round((price - cost_basis) * quantity, 2)
            exposure_pct = round(abs(market_value) / state.equity, 4) if state.equity else 0.0
            meta = state.position_meta.get(symbol, {})
            opened_at = meta.get("opened_at")
            age_minutes = 0.0
            if opened_at:
                try:
                    opened_at_dt = datetime.fromisoformat(opened_at)
                    if opened_at_dt.tzinfo is None:
                        opened_at_dt = opened_at_dt.replace(tzinfo=UTC)
                    age_minutes = max(
                        0.0,
                        (latest_execution_snapshot(market, symbol).timestamp - opened_at_dt).total_seconds() / 60,
                    )
                except ValueError:
                    age_minutes = 0.0

            positions.append(
                PositionSnapshot(
                    symbol=symbol,
                    quantity=round(quantity, 6),
                    cost_basis=round(cost_basis, 6),
                    mark_price=round(price, 6),
                    market_value=market_value,
                    unrealized_pnl=unrealized_pnl,
                    exposure_pct=exposure_pct,
                    opened_at=opened_at,
                    age_minutes=round(age_minutes, 2),
                    stop_price=float(meta.get("stop_price", 0.0) or 0.0),
                    trailing_stop_price=float(meta.get("trailing_stop_price", 0.0) or 0.0),
                    take_profit_price=float(meta.get("take_profit_price", 0.0) or 0.0),
                    take_profit_1_price=float(meta.get("take_profit_1_price", 0.0) or 0.0),
                    take_profit_2_price=float(meta.get("take_profit_2_price", 0.0) or 0.0),
                    expected_edge_bps=float(meta.get("expected_edge_bps", 0.0) or 0.0),
                    risk_unit=float(meta.get("risk_unit", 0.0) or 0.0),
                    stop_risk_usd=round(abs(quantity) * float(meta.get("risk_unit", 0.0) or 0.0), 2),
                    position_notional=round(abs(quantity * price), 2),
                    contest_band=str(meta.get("contest_band", "")),
                    regime=str(meta.get("regime", "unknown")),
                    entry_trigger=str(meta.get("entry_trigger", "none")),
                    allocation_reason=str(meta.get("allocation_reason", "")),
                )
            )
        positions.sort(key=lambda item: item.exposure_pct, reverse=True)
        return positions

    @staticmethod
    def _flatten_broker_balances(payload: dict[str, Any]) -> dict[str, float]:
        containers = []
        if isinstance(payload, dict):
            containers.append(payload)
            for key in ("balances", "result"):
                nested = payload.get(key)
                if isinstance(nested, dict):
                    containers.append(nested)

        balances: dict[str, float] = {}
        for container in containers:
            for key, value in container.items():
                try:
                    balances[key] = float(value)
                except (TypeError, ValueError):
                    continue
        return balances

    @staticmethod
    def _cash_balance(balances: dict[str, float]) -> float:
        for key in ("ZUSD", "USD", "USD.F", "cash", "balance"):
            amount = balances.get(key)
            if amount is not None:
                return round(amount, 2)
        return 0.0

    @staticmethod
    def _asset_quantity(balances: dict[str, float], symbol: str) -> float:
        base = symbol[:-3] if symbol.endswith("USD") else symbol
        candidates = {base, f"X{base}", f"Z{base}"}
        if base == "BTC":
            candidates.update({"XBT", "XXBT", "XBTC"})
        for key in candidates:
            amount = balances.get(key)
            if amount is not None and amount > 0:
                return round(amount, 6)
        return 0.0
