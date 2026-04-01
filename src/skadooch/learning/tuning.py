"""Walk-Forward Auto-Tuning Optimizer.

This module periodically searches through a grid of hyperparameter configurations
to discover the optimal settings for the current market regime, then updates
the live configuration asynchronously.
"""

from __future__ import annotations

import itertools
import logging
from dataclasses import replace
from datetime import UTC, datetime
from typing import Iterator

from skadooch.market import SymbolMarketWindow, normalize_market_input
from skadooch.pipeline import BacktestEngine
from skadooch.risk.engine import RiskConfig
from skadooch.schemas.models import MarketSnapshot
from skadooch.strategy.engine import StrategyConfig

logger = logging.getLogger("skadooch.learning.tuning")

def _grid_search_params() -> Iterator[tuple[StrategyConfig, RiskConfig]]:
    """Yields a grid of complementary Strategy and Risk configurations."""
    rsi_periods = [5, 7, 10, 14]
    atr_stops = [0.5, 0.8, 1.0, 1.2]
    min_scores = [0.22, 0.30, 0.35]

    for rsi, atr_stop, min_score in itertools.product(rsi_periods, atr_stops, min_scores):
        strat_cfg = StrategyConfig(
            rsi_period=rsi,
            min_buy_score=min_score,
            atr_period=max(5, rsi), 
            bb_period=max(5, rsi),
            breakout_buffer_bps=2.0 if min_score > 0.3 else 3.0,
        )
        risk_cfg = RiskConfig(
            atr_stop_multiple=atr_stop,
            min_signal_score=min_score,
        )
        yield strat_cfg, risk_cfg

def run_optimizer(
    historical_snapshots: dict[str, list[MarketSnapshot]] | dict[str, SymbolMarketWindow],
    initial_cash: float = 10_000.0,
) -> tuple[StrategyConfig, RiskConfig]:
    """Run a walk-forward optimization on the given historical window and return optimal configs."""
    logger.info("Starting Walk-Forward Auto-Tuning optimization...")
    market = normalize_market_input(historical_snapshots)
    if not market:
        return StrategyConfig(), RiskConfig()

    best_pnl = float('-inf')
    best_config: tuple[StrategyConfig, RiskConfig] = (StrategyConfig(), RiskConfig())
    iterations = 0

    for strat_cfg, risk_cfg in _grid_search_params():
        try:
            engine = BacktestEngine(strategy_config=strat_cfg, risk_config=risk_cfg)
            result = engine.run(market, initial_cash=initial_cash)
            iterations += 1
            
            score = result.final_equity - initial_cash
            sharpe = 0.0
            if result.equity_curve and len(result.equity_curve) > 1:
                from statistics import mean, pstdev
                import math
                returns = []
                for prev, curr in zip(result.equity_curve[:-1], result.equity_curve[1:]):
                    if prev:
                        returns.append((curr / prev) - 1)
                if returns:
                    vol = pstdev(returns)
                    if vol > 0:
                        sharpe = (mean(returns) / vol) * math.sqrt(len(returns))
            
            # Combine PnL and Sharpe for unified optimization objective
            if sharpe > 0:
                score *= (1.0 + (sharpe / 10.0))
                
            if result.max_drawdown > 0.15:
                score -= abs(score) * result.max_drawdown * 2.0
            
            if score > best_pnl:
                best_pnl = score
                best_config = (strat_cfg, risk_cfg)
        except Exception as exc:
            logger.warning(f"Param combination failed: {exc}")
            continue

    logger.info(f"Optimization complete ({iterations} runs). Best PnL Score: {best_pnl:.2f}")
    return best_config
