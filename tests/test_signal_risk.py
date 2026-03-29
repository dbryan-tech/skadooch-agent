from __future__ import annotations

from datetime import UTC, datetime, timedelta

from skadooch.risk.engine import PortfolioState, RiskConfig, RiskEngine
from skadooch.strategy.engine import StrategyConfig, StrategyEngine


def test_strategy_builds_feature_vectors_and_bullish_alpha_for_a_small_basket(bullish_basket_snapshots):
    engine = StrategyEngine(StrategyConfig())

    result = engine.evaluate_market(bullish_basket_snapshots)

    assert set(result.feature_vectors) == {"BTCUSD", "ETHUSD", "SOLUSD"}
    assert result.regimes["BTCUSD"].regime == "bullish"
    assert result.signals["BTCUSD"].action == "buy"
    assert result.signals["ETHUSD"].style in {"trend", "mean_reversion"}
    assert result.feature_vectors["BTCUSD"].correlation_to_benchmark == 1.0


def test_strategy_suppresses_entries_when_the_basket_is_choppy(choppy_basket_snapshots):
    engine = StrategyEngine(StrategyConfig())

    result = engine.evaluate_market(choppy_basket_snapshots)

    assert all(regime.regime == "choppy" for regime in result.regimes.values())
    assert all(signal.action in {"hold", "sell"} for signal in result.signals.values())


def test_portfolio_allocator_respects_symbol_and_total_exposure_caps(bullish_basket_snapshots):
    strategy = StrategyEngine(StrategyConfig())
    risk = RiskEngine(
        RiskConfig(
            max_position_notional=2_000,
            total_exposure_cap=0.72,
            max_symbol_weight=0.30,
        )
    )

    strategy_output = strategy.evaluate_market(bullish_basket_snapshots)
    assessment = risk.assess_portfolio(
        strategy_output=strategy_output,
        state=PortfolioState(cash=10_000, equity=10_000),
        mode="sandbox",
    )

    buy_targets = [target for target in assessment.targets if target.side == "buy"]

    assert assessment.risk_state.kill_switch_active is False
    assert buy_targets
    assert sum(target.target_weight for target in buy_targets) <= 0.72
    assert all(target.target_weight <= 0.30 for target in buy_targets)


def test_risk_engine_triggers_drawdown_kill_switch_and_blocks_new_entries(bullish_basket_snapshots):
    strategy = StrategyEngine(StrategyConfig())
    risk = RiskEngine(RiskConfig(max_position_notional=2_000, drawdown_kill_switch_pct=0.08))

    strategy_output = strategy.evaluate_market(bullish_basket_snapshots)
    assessment = risk.assess_portfolio(
        strategy_output=strategy_output,
        state=PortfolioState(
            cash=9_100,
            equity=9_100,
            starting_equity=10_000,
            peak_equity=10_500,
            day_pnl=-250,
        ),
        mode="sandbox",
    )

    assert assessment.risk_state.kill_switch_active is True
    assert assessment.targets == []
    assert "drawdown kill switch" in " ".join(assessment.risk_state.reasons).lower()


def test_risk_engine_blocks_stale_data_and_cooldown_entries(bullish_basket_snapshots):
    strategy = StrategyEngine(StrategyConfig())
    risk = RiskEngine(RiskConfig(max_position_notional=2_000, stale_after_minutes=30, cooldown_cycles=2))

    strategy_output = strategy.evaluate_market(bullish_basket_snapshots)
    stale_time = datetime(2026, 3, 29, 20, 0, tzinfo=UTC)
    assessment = risk.assess_portfolio(
        strategy_output=strategy_output,
        state=PortfolioState(cash=10_000, equity=10_000, cooldown_remaining_cycles=1),
        mode="sandbox",
        evaluated_at=stale_time,
    )

    assert assessment.targets == []
    reasons = " ".join(assessment.risk_state.reasons).lower()
    assert "cooldown" in reasons
    assert "stale" in reasons
