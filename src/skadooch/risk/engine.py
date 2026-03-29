from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from skadooch.schemas.models import PortfolioAssessment, PortfolioRiskState, PortfolioTarget, StrategyOutput


@dataclass(slots=True)
class RiskConfig:
    max_position_notional: float = 2_000.0
    risk_per_trade: float = 0.01
    daily_loss_limit_pct: float = 0.03
    min_signal_score: float = 0.55
    stop_loss_pct: float = 0.03
    take_profit_pct: float = 0.06
    stale_after_minutes: int = 180
    total_exposure_cap: float = 0.72
    max_symbol_weight: float = 0.30
    drawdown_kill_switch_pct: float = 0.08
    cooldown_cycles: int = 2
    allow_live: bool = False


@dataclass(slots=True)
class PortfolioState:
    cash: float
    equity: float
    starting_equity: float | None = None
    peak_equity: float | None = None
    day_pnl: float = 0.0
    positions: dict[str, float] = field(default_factory=dict)
    position_costs: dict[str, float] = field(default_factory=dict)
    consecutive_loss_cycles: int = 0
    cooldown_remaining_cycles: int = 0

    def __post_init__(self) -> None:
        if self.starting_equity is None:
            self.starting_equity = self.equity
        if self.peak_equity is None:
            self.peak_equity = max(self.equity, self.starting_equity)


class RiskEngine:
    def __init__(self, config: RiskConfig) -> None:
        self.config = config

    def assess_portfolio(
        self,
        strategy_output: StrategyOutput,
        state: PortfolioState,
        mode: str,
        evaluated_at: datetime | None = None,
    ) -> PortfolioAssessment:
        reasons: list[str] = []
        latest_timestamps = [feature.timestamp for feature in strategy_output.feature_vectors.values()]
        latest_timestamp = min(latest_timestamps)

        if evaluated_at is not None:
            age_seconds = (evaluated_at - latest_timestamp).total_seconds()
            if age_seconds > self.config.stale_after_minutes * 60:
                reasons.append("stale market data")

        daily_loss_stop = False
        if state.starting_equity:
            daily_loss_pct = abs(min(state.day_pnl, 0)) / state.starting_equity
            if daily_loss_pct >= self.config.daily_loss_limit_pct:
                daily_loss_stop = True
                reasons.append("daily loss stop reached")

        drawdown = 0.0
        if state.peak_equity:
            drawdown = max(0.0, (state.peak_equity - state.equity) / state.peak_equity)
            if drawdown >= self.config.drawdown_kill_switch_pct:
                reasons.append("drawdown kill switch active")

        cooldown_active = state.cooldown_remaining_cycles > 0
        if cooldown_active:
            reasons.append("cooldown active after recent losses")

        live_allowed = mode != "live" or self.config.allow_live
        if not live_allowed:
            reasons.append("live trading disabled")

        kill_switch_active = any(reason.startswith("drawdown kill switch") for reason in reasons)
        block_new_exposure = bool(reasons)

        desired_targets: dict[str, PortfolioTarget] = {}
        total_weight = 0.0
        if not block_new_exposure:
            for symbol, signal in strategy_output.signals.items():
                feature = strategy_output.feature_vectors[symbol]
                if signal.action != "buy" or signal.score < self.config.min_signal_score or signal.regime != "bullish":
                    continue
                proposed_weight = min(self.config.max_symbol_weight, max(signal.score - 0.45, 0.0))
                if proposed_weight <= 0:
                    continue
                total_weight += proposed_weight
                desired_targets[symbol] = PortfolioTarget(
                    symbol=symbol,
                    side="buy",
                    target_weight=proposed_weight,
                    target_notional=0.0,
                    quantity=0.0,
                    regime=signal.regime,
                    signal_score=signal.score,
                    rationale=signal.rationale,
                )

        scale = min(1.0, self.config.total_exposure_cap / total_weight) if total_weight else 0.0
        rebalanced_targets: list[PortfolioTarget] = []
        total_target_weight = 0.0
        total_target_notional = 0.0
        epsilon_notional = max(1.0, state.equity * 0.001)

        for symbol, candidate in desired_targets.items():
            feature = strategy_output.feature_vectors[symbol]
            weight = round(candidate.target_weight * scale, 4)
            target_notional = min(round(state.equity * weight, 2), self.config.max_position_notional)
            desired_targets[symbol] = PortfolioTarget(
                symbol=symbol,
                side="buy",
                target_weight=weight,
                target_notional=target_notional,
                quantity=0.0,
                regime=candidate.regime,
                signal_score=candidate.signal_score,
                rationale=candidate.rationale,
            )
            total_target_weight += weight
            total_target_notional += target_notional

        for symbol, feature in strategy_output.feature_vectors.items():
            current_quantity = state.positions.get(symbol, 0.0)
            current_notional = round(current_quantity * feature.latest_price, 2)
            desired = desired_targets.get(symbol)
            desired_notional = desired.target_notional if desired else 0.0
            desired_weight = desired.target_weight if desired else 0.0
            signal = strategy_output.signals[symbol]

            delta_notional = round(desired_notional - current_notional, 2)
            if abs(delta_notional) < epsilon_notional:
                continue

            side = "buy" if delta_notional > 0 else "sell"
            quantity = round(abs(delta_notional) / feature.latest_price, 6) if feature.latest_price else 0.0
            if side == "sell":
                quantity = current_quantity if desired_notional <= 0 else min(quantity, current_quantity)
            if quantity <= 0:
                continue

            rationale = list(signal.rationale)
            rationale.append(
                "rebalance to target exposure" if desired_notional > 0 else "exit exposure because target weight is zero"
            )
            rebalanced_targets.append(
                PortfolioTarget(
                    symbol=symbol,
                    side=side,
                    target_weight=desired_weight,
                    target_notional=desired_notional,
                    quantity=quantity,
                    regime=signal.regime,
                    signal_score=signal.score,
                    rationale=rationale,
                )
            )

        if not rebalanced_targets:
            return PortfolioAssessment(
                risk_state=PortfolioRiskState(
                    approved=False,
                    kill_switch_active=kill_switch_active,
                    cooldown_active=cooldown_active,
                    daily_loss_stop=daily_loss_stop,
                    drawdown=round(drawdown, 4),
                    total_target_weight=round(total_target_weight, 4),
                    total_target_notional=round(total_target_notional, 2),
                    live_allowed=live_allowed,
                    reasons=reasons or ["portfolio already aligned with target exposure"],
                ),
                targets=[],
            )

        return PortfolioAssessment(
            risk_state=PortfolioRiskState(
                approved=True,
                kill_switch_active=kill_switch_active,
                cooldown_active=cooldown_active,
                daily_loss_stop=daily_loss_stop,
                drawdown=round(drawdown, 4),
                total_target_weight=round(total_target_weight, 4),
                total_target_notional=round(total_target_notional, 2),
                live_allowed=live_allowed,
                reasons=reasons,
            ),
            targets=rebalanced_targets,
        )
