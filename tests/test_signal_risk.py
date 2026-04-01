from __future__ import annotations

from datetime import UTC, datetime, timedelta

from skadooch.schemas.models import AlphaSignal, FeatureVector, PortfolioRiskState, RegimeState, StrategyOutput
from skadooch.risk.engine import PortfolioState, RiskConfig, RiskEngine
from skadooch.strategy.engine import StrategyConfig, StrategyEngine


def test_strategy_ranks_bullish_candidates_for_an_expanded_basket(expanded_bullish_basket_snapshots):
    engine = StrategyEngine(StrategyConfig(confluence_min_signals=0, min_buy_score=0.1, fee_drag_bps=0.0))

    result = engine.evaluate_market(expanded_bullish_basket_snapshots)

    assert set(result.feature_vectors) == {"BTCUSD", "ETHUSD", "SOLUSD", "ADAUSD", "XRPUSD"}
    assert len(result.ranked_signals) == 5
    assert result.feature_vectors["BTCUSD"].correlation_to_benchmark == 1.0
    assert result.ranked_signals[0].score >= result.ranked_signals[-1].score
    assert result.ranked_signals[0].action == "buy"
    assert result.ranked_signals[0].regime in {"trending_up", "breakout", "mean_revert"}
    assert any(regime.regime in {"trending_up", "breakout"} for regime in result.regimes.values())


def test_strategy_suppresses_entries_when_the_basket_is_choppy(choppy_basket_snapshots):
    engine = StrategyEngine(StrategyConfig(confluence_min_signals=0, min_buy_score=0.1, fee_drag_bps=0.0))

    result = engine.evaluate_market(choppy_basket_snapshots)

    assert len(result.ranked_signals) == 3
    buy_signals = [signal for signal in result.ranked_signals if signal.action == "buy"]
    assert not buy_signals or max(signal.score for signal in buy_signals) < 0.55


def test_portfolio_allocator_limits_targets_to_top_three_and_respects_exposure_caps(expanded_bullish_basket_snapshots):
    strategy = StrategyEngine(StrategyConfig(confluence_min_signals=0, min_buy_score=0.1, fee_drag_bps=0.0))
    risk = RiskEngine(
        RiskConfig(
            min_expected_edge_bps=0.0,
            min_signal_score=0.1,
            max_position_notional=2_000,
            total_exposure_cap=0.60,
            max_symbol_weight=0.22,
            max_positions=3,
        )
    )

    strategy_output = strategy.evaluate_market(expanded_bullish_basket_snapshots)
    assessment = risk.assess_portfolio(
        strategy_output=strategy_output,
        state=PortfolioState(cash=10_000, equity=10_000),
        mode="paper",
    )

    buy_targets = [target for target in assessment.targets if target.side == "buy"]

    assert assessment.risk_state.kill_switch_active is False
    assert buy_targets
    assert len(buy_targets) <= 3
    assert sum(target.target_weight for target in buy_targets) <= 0.60
    assert all(target.target_weight <= 0.22 for target in buy_targets)
    assert all(target.symbol in {signal.symbol for signal in strategy_output.ranked_signals[:3]} for target in buy_targets)


def test_risk_engine_triggers_drawdown_kill_switch_and_blocks_new_entries(expanded_bullish_basket_snapshots):
    strategy = StrategyEngine(StrategyConfig(confluence_min_signals=0, min_buy_score=0.1, fee_drag_bps=0.0))
    risk = RiskEngine(RiskConfig(min_expected_edge_bps=0.0, min_signal_score=0.1, max_position_notional=2_000, drawdown_kill_switch_pct=0.08))

    strategy_output = strategy.evaluate_market(expanded_bullish_basket_snapshots)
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


def test_risk_engine_blocks_stale_data_and_cooldown_entries(expanded_bullish_basket_snapshots):
    strategy = StrategyEngine(StrategyConfig(confluence_min_signals=0, min_buy_score=0.1, fee_drag_bps=0.0))
    risk = RiskEngine(RiskConfig(min_expected_edge_bps=0.0, min_signal_score=0.1, max_position_notional=2_000, stale_after_minutes=30, cooldown_cycles=2))

    strategy_output = strategy.evaluate_market(expanded_bullish_basket_snapshots)
    stale_time = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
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


def test_risk_engine_exits_an_open_position_when_trailing_stop_is_breached():
    timestamp = datetime(2026, 3, 29, 12, 0, tzinfo=UTC)
    strategy_output = StrategyOutput(
        feature_vectors={
            "BTCUSD": FeatureVector(
                symbol="BTCUSD",
                timestamp=timestamp,
                latest_price=108.0,
                fast_ma=111.0,
                slow_ma=110.0,
                momentum_1h=-0.01,
                momentum_4h=0.02,
                volatility=0.01,
                pullback=0.03,
                relative_strength=0.05,
                correlation_to_benchmark=1.0,
            )
        },
        regimes={
            "BTCUSD": RegimeState(
                symbol="BTCUSD",
                regime="trending_up",
                trend_score=0.01,
                volatility_score=0.8,
                confidence=0.7,
                rationale=["uptrend persists"],
            )
        },
        signals={
            "BTCUSD": AlphaSignal(
                symbol="BTCUSD",
                action="buy",
                style="trend",
                score=0.40,  # Low conviction so the trailing stop triggers normally
                regime="trending_up",
                target_bias=1500.0,
                rationale=["trend continuation favored"],
            )
        },
        ranked_signals=[],
        benchmark_symbol="BTCUSD",
    )
    risk = RiskEngine(RiskConfig(min_expected_edge_bps=0.0, min_signal_score=0.1))

    assessment = risk.assess_portfolio(
        strategy_output=strategy_output,
        state=PortfolioState(
            cash=9_000,
            equity=10_800,
            starting_equity=10_000,
            peak_equity=10_900,
            positions={"BTCUSD": 1.0},
            position_costs={"BTCUSD": 100.0},
            position_meta={
                "BTCUSD": {
                    "opened_at": (timestamp - timedelta(minutes=40)).isoformat(),
                    "high_water_mark": 115.0,
                    "trailing_stop_price": 109.0,
                    "stop_price": 97.0,
                    "take_profit_price": 114.0,
                }
            },
        ),
        mode="paper",
        evaluated_at=timestamp,
    )

    assert any(target.side == "sell" and target.symbol == "BTCUSD" for target in assessment.targets)


def test_strategy_uses_dual_timeframe_context_for_fast_entries(dual_timeframe_market):
    engine = StrategyEngine(StrategyConfig(confluence_min_signals=0, min_buy_score=0.1, fee_drag_bps=0.0))

    result = engine.evaluate_market(dual_timeframe_market)

    assert result.feature_vectors["BTCUSD"].execution_interval_minutes == 5
    assert result.feature_vectors["BTCUSD"].regime_interval_minutes == 60
    assert result.feature_vectors["BTCUSD"].expected_edge_bps > 0
    assert result.ranked_signals[0].symbol == "BTCUSD"
    assert result.regimes["SOLUSD"].regime == "trending_down"


def test_risk_engine_blocks_new_entries_when_execution_feed_is_stale(dual_timeframe_market):
    strategy = StrategyEngine(StrategyConfig(confluence_min_signals=0, min_buy_score=0.1, fee_drag_bps=0.0))
    risk = RiskEngine(RiskConfig(min_expected_edge_bps=0.0, min_signal_score=0.1, execution_stale_after_seconds=120, regime_stale_after_seconds=1_200))
    strategy_output = strategy.evaluate_market(dual_timeframe_market)
    stale_time = dual_timeframe_market["BTCUSD"].execution[-1].timestamp + timedelta(seconds=180)

    assessment = risk.assess_portfolio(
        strategy_output=strategy_output,
        state=PortfolioState(cash=50_000, equity=50_000),
        mode="paper",
        evaluated_at=stale_time,
    )

    assert assessment.targets == []
    assert "execution market data stale" in " ".join(assessment.risk_state.reasons).lower()
