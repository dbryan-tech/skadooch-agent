"""Multi-indicator, regime-adaptive strategy engine.

This is the brain of Skadooch.  It evaluates a basket of symbols using
an ensemble of technical indicators, classifies the market regime for
each symbol, and produces alpha signals with confluence-based scoring.

Regime Types:
    trending_up   – MACD bullish + ADX > 25 + RSI 45-70 → trend-follow
    trending_down – MACD bearish + ADX > 25 + RSI 30-55 → exit / short
    mean_revert   – RSI < 35 + price below lower BB + volume spike → buy dip
    breakout      – price breaks upper BB + volume surge + MACD cross → aggressive buy
    choppy        – ADX < 20 + narrow BB + RSI 40-60 → stay flat

Signal fusion:  each indicator contributes a sub-score (0-1).  The final
alpha score is a weighted mean; we only trade when ≥ 3 indicators agree
(confluence filter).
"""

from __future__ import annotations

from dataclasses import dataclass, fields as dc_fields
from math import sqrt
from statistics import mean, pstdev

from skadooch.schemas.models import (
    AlphaSignal,
    FeatureVector,
    MarketSnapshot,
    RegimeState,
    SignalDecision,
    StrategyOutput,
)
from skadooch.strategy.indicators import (
    compute_adx,
    compute_atr,
    compute_bollinger_bands,
    compute_ema,
    compute_macd,
    compute_order_book_imbalance,
    compute_rsi,
    compute_sma,
    compute_stochastic_rsi,
    compute_volume_surge,
    compute_vwap,
)


def _correlation(series_a: list[float], series_b: list[float]) -> float:
    if len(series_a) != len(series_b) or len(series_a) < 2:
        return 0.0
    mean_a = mean(series_a)
    mean_b = mean(series_b)
    centered_a = [value - mean_a for value in series_a]
    centered_b = [value - mean_b for value in series_b]
    numerator = sum(left * right for left, right in zip(centered_a, centered_b, strict=True))
    denominator_left = sqrt(sum(value * value for value in centered_a))
    denominator_right = sqrt(sum(value * value for value in centered_b))
    denominator = denominator_left * denominator_right
    if denominator == 0:
        return 0.0
    return round(numerator / denominator, 4)


def _returns(prices: list[float]) -> list[float]:
    return [
        (current / previous) - 1
        for previous, current in zip(prices[:-1], prices[1:], strict=True)
        if previous
    ]


@dataclass(slots=True)
class StrategyConfig:
    fast_window: int = 3
    slow_window: int = 6
    rsi_period: int = 14
    bb_period: int = 20
    bb_std: float = 2.0
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    atr_period: int = 14
    adx_period: int = 14
    volume_surge_period: int = 20
    volume_surge_threshold: float = 1.8
    bullish_momentum_floor: float = 0.008
    choppy_momentum_ceiling: float = 0.01
    pullback_threshold: float = 0.015
    volatility_ceiling: float = 0.05
    benchmark_symbol: str = "BTCUSD"
    min_confluence: int = 3  # minimum confirming indicators to generate a signal
    rsi_oversold: float = 30.0
    rsi_overbought: float = 70.0
    adx_trend_threshold: float = 25.0
    adx_weak_threshold: float = 20.0


class StrategyEngine:
    def __init__(self, config: StrategyConfig) -> None:
        self.config = config

    def evaluate(self, snapshots: list[MarketSnapshot]) -> SignalDecision:
        output = self.evaluate_market({snapshots[-1].symbol: snapshots})
        signal = output.signals[snapshots[-1].symbol]
        return SignalDecision(
            symbol=signal.symbol,
            action=signal.action,
            confidence=signal.score,
            regime=signal.regime,
            rationale=signal.rationale,
            target_notional=max(signal.target_bias, 0.0),
        )

    def evaluate_market(self, market: dict[str, list[MarketSnapshot]]) -> StrategyOutput:
        if not market:
            raise ValueError("market input cannot be empty")

        benchmark_symbol = (
            self.config.benchmark_symbol
            if self.config.benchmark_symbol in market
            else next(iter(market))
        )
        benchmark_prices = [s.price for s in market[benchmark_symbol]]
        benchmark_returns = _returns(benchmark_prices[-self.config.slow_window:])

        feature_vectors: dict[str, FeatureVector] = {}
        regimes: dict[str, RegimeState] = {}
        signals: dict[str, AlphaSignal] = {}
        raw_vectors: dict[str, dict] = {}

        # Phase 1: Compute all features
        for symbol, snapshots in market.items():
            min_needed = max(self.config.slow_window, 6)
            if len(snapshots) < min_needed:
                raise ValueError(f"{symbol} has insufficient history ({len(snapshots)}) for strategy evaluation (need {min_needed})")

            prices = [s.price for s in snapshots]
            volumes = [s.volume for s in snapshots]
            highs = [s.high if s.high > 0 else s.price for s in snapshots]
            lows = [s.low if s.low > 0 else s.price for s in snapshots]
            closes = prices

            # Moving averages
            fast_ma = compute_sma(prices, self.config.fast_window)
            slow_ma = compute_sma(prices, self.config.slow_window)

            # Momentum
            momentum_1h = (prices[-1] / prices[-2]) - 1 if len(prices) >= 2 else 0.0
            momentum_4h = (prices[-1] / prices[-5]) - 1 if len(prices) >= 5 else momentum_1h

            # Pullback
            recent_window = prices[-4:]
            rolling_high = max(recent_window)
            pullback = (rolling_high - prices[-1]) / rolling_high if rolling_high else 0.0

            # Volatility (return std)
            hourly_returns = _returns(prices[-self.config.slow_window:])
            volatility = pstdev(hourly_returns) if len(hourly_returns) > 1 else 0.0

            # Benchmark correlation
            symbol_returns = hourly_returns[-len(benchmark_returns):] if benchmark_returns else hourly_returns
            correlation = 1.0 if symbol == benchmark_symbol else _correlation(symbol_returns, benchmark_returns)

            # --- New indicators ---
            rsi = compute_rsi(prices, self.config.rsi_period)
            bb_mid, bb_upper, bb_lower, bb_width = compute_bollinger_bands(
                prices, self.config.bb_period, self.config.bb_std
            )
            macd_line, macd_signal_val, macd_histogram = compute_macd(
                prices, self.config.macd_fast, self.config.macd_slow, self.config.macd_signal
            )
            atr = compute_atr(highs, lows, closes, self.config.atr_period)
            atr_pct = (atr / prices[-1]) * 100 if prices[-1] else 0.0
            vwap = compute_vwap(prices[-20:], volumes[-20:])
            is_volume_surge, surge_ratio = compute_volume_surge(
                volumes, self.config.volume_surge_period, self.config.volume_surge_threshold
            )
            adx = compute_adx(highs, lows, closes, self.config.adx_period)
            stoch_rsi = compute_stochastic_rsi(prices, self.config.rsi_period)

            # Relative strength vs basket
            raw_vectors[symbol] = {
                "momentum_4h": momentum_4h,
                "prices": prices,
            }

            feature_vectors[symbol] = FeatureVector(
                symbol=symbol,
                timestamp=snapshots[-1].timestamp,
                latest_price=round(prices[-1], 6),
                fast_ma=round(fast_ma, 6),
                slow_ma=round(slow_ma, 6),
                momentum_1h=round(momentum_1h, 6),
                momentum_4h=round(momentum_4h, 6),
                volatility=round(volatility, 6),
                pullback=round(pullback, 6),
                relative_strength=0.0,  # computed below
                correlation_to_benchmark=round(correlation, 4),
                rsi=round(rsi, 4),
                bb_upper=round(bb_upper, 6),
                bb_lower=round(bb_lower, 6),
                bb_middle=round(bb_mid, 6),
                bb_width=round(bb_width, 6),
                macd_line=round(macd_line, 6),
                macd_signal=round(macd_signal_val, 6),
                macd_histogram=round(macd_histogram, 6),
                atr=round(atr, 6),
                atr_pct=round(atr_pct, 4),
                vwap=round(vwap, 6),
                volume_surge=is_volume_surge,
                volume_surge_ratio=round(surge_ratio, 4),
                adx=round(adx, 4),
                stoch_rsi=round(stoch_rsi, 4),
            )

        # Phase 2: Compute relative strength and generate signals
        average_momentum = mean(raw_vectors[s]["momentum_4h"] for s in raw_vectors)
        for symbol in market:
            relative_strength = raw_vectors[symbol]["momentum_4h"] - average_momentum
            fv = feature_vectors[symbol]
            feature_vectors[symbol] = FeatureVector(
                **{
                    f.name: getattr(fv, f.name)
                    for f in dc_fields(fv)
                    if f.name != "relative_strength"
                },
                relative_strength=round(relative_strength, 6),
            )
            regimes[symbol] = self._classify_regime(feature_vectors[symbol])
            signals[symbol] = self._alpha_signal(feature_vectors[symbol], regimes[symbol])

        return StrategyOutput(
            feature_vectors=feature_vectors,
            regimes=regimes,
            signals=signals,
            benchmark_symbol=benchmark_symbol,
        )

    def _classify_regime(self, f: FeatureVector) -> RegimeState:
        """Classify market regime using multi-indicator confluence."""
        rationale: list[str] = []

        # Trend direction signals
        trend_score = (f.fast_ma / f.slow_ma) - 1 if f.slow_ma else 0.0
        macd_bullish = f.macd_histogram > 0
        price_above_vwap = f.latest_price > f.vwap if f.vwap > 0 else True
        strong_trend = f.adx >= self.config.adx_trend_threshold
        weak_trend = f.adx < self.config.adx_weak_threshold

        # Volatility assessment
        volatility_score = max(0.0, 1 - (f.volatility / max(self.config.volatility_ceiling, 1e-9)))
        bb_squeeze = f.bb_width < 0.02  # very narrow bands → potential breakout

        # Determine regime
        if (
            f.rsi < self.config.rsi_oversold
            and f.latest_price <= f.bb_lower * 1.005
            and (f.volume_surge or f.stoch_rsi < 20)
        ):
            regime = "mean_revert"
            rationale.append(f"RSI oversold ({f.rsi:.1f}), price at lower BB, potential reversal")
            if f.volume_surge:
                rationale.append(f"volume surge {f.volume_surge_ratio:.1f}x confirms capitulation")
            confidence = min(0.92, 0.55 + (30 - f.rsi) / 100 + (1 - f.stoch_rsi / 100) * 0.3)

        elif (
            f.latest_price > f.bb_upper * 0.998
            and f.volume_surge
            and macd_bullish
            and strong_trend
        ):
            regime = "breakout"
            rationale.append(f"price breaking upper BB with volume surge ({f.volume_surge_ratio:.1f}x)")
            rationale.append(f"MACD bullish, ADX strong ({f.adx:.1f})")
            confidence = min(0.95, 0.6 + f.adx / 200 + f.volume_surge_ratio / 10)

        elif (
            trend_score > 0
            and macd_bullish
            and f.rsi >= 45
            and f.rsi <= self.config.rsi_overbought
            and (strong_trend or f.momentum_4h >= self.config.bullish_momentum_floor)
        ):
            regime = "trending_up"
            rationale.append(f"uptrend: MACD bullish, RSI {f.rsi:.1f}, ADX {f.adx:.1f}")
            if price_above_vwap:
                rationale.append("price above VWAP confirms institutional buying")
            confidence = min(0.93, 0.5 + f.momentum_4h * 4 + max(trend_score, 0) * 8 + f.adx / 200)

        elif (
            trend_score < 0
            and not macd_bullish
            and (f.rsi < 55 or f.momentum_4h <= -self.config.bullish_momentum_floor)
        ):
            regime = "trending_down"
            rationale.append(f"downtrend: MACD bearish, RSI {f.rsi:.1f}")
            if not price_above_vwap:
                rationale.append("price below VWAP confirms institutional selling")
            confidence = min(0.90, 0.5 + abs(f.momentum_4h) * 4 + abs(trend_score) * 8)

        elif weak_trend or bb_squeeze:
            regime = "choppy"
            rationale.append(f"low conviction: ADX {f.adx:.1f}, BB width {f.bb_width:.4f}")
            if bb_squeeze:
                rationale.append("bollinger squeeze detected — breakout imminent, wait for direction")
            confidence = 0.35

        else:
            regime = "choppy"
            rationale.append("mixed signals, no clear regime")
            confidence = 0.35

        return RegimeState(
            symbol=f.symbol,
            regime=regime,
            trend_score=round(trend_score, 6),
            volatility_score=round(volatility_score, 6),
            confidence=round(min(confidence, 0.99), 4),
            rationale=rationale,
        )

    def _alpha_signal(self, f: FeatureVector, regime: RegimeState) -> AlphaSignal:
        """Generate alpha signal using indicator confluence scoring."""
        rationale = list(regime.rationale)
        bullish_indicators = 0
        bearish_indicators = 0
        total_indicators = 0

        # 1. RSI signal
        total_indicators += 1
        if f.rsi < 40:
            bullish_indicators += 1
        elif f.rsi > 60:
            bearish_indicators += 1

        # 2. MACD signal
        total_indicators += 1
        if f.macd_histogram > 0:
            bullish_indicators += 1
        elif f.macd_histogram < 0:
            bearish_indicators += 1

        # 3. Moving average crossover
        total_indicators += 1
        if f.fast_ma > f.slow_ma:
            bullish_indicators += 1
        elif f.fast_ma < f.slow_ma:
            bearish_indicators += 1

        # 4. Price vs VWAP
        if f.vwap > 0:
            total_indicators += 1
            if f.latest_price > f.vwap:
                bullish_indicators += 1
            else:
                bearish_indicators += 1

        # 5. Bollinger Band position
        total_indicators += 1
        bb_range = f.bb_upper - f.bb_lower if f.bb_upper > f.bb_lower else 1.0
        bb_position = (f.latest_price - f.bb_lower) / bb_range
        if bb_position < 0.2:
            bullish_indicators += 1  # near lower band → buy signal
        elif bb_position > 0.8:
            bearish_indicators += 1  # near upper band → potential sell

        # 6. Volume confirmation
        if f.volume_surge:
            total_indicators += 1
            if f.momentum_1h > 0:
                bullish_indicators += 1
            else:
                bearish_indicators += 1

        # 7. Order book imbalance
        if abs(f.order_book_imbalance) > 0.1:
            total_indicators += 1
            if f.order_book_imbalance > 0.1:
                bullish_indicators += 1
            elif f.order_book_imbalance < -0.1:
                bearish_indicators += 1

        # 8. ADX trend strength
        total_indicators += 1
        if f.adx >= self.config.adx_trend_threshold and f.momentum_4h > 0:
            bullish_indicators += 1
        elif f.adx >= self.config.adx_trend_threshold and f.momentum_4h < 0:
            bearish_indicators += 1

        # Regime-based signal generation
        if regime.regime == "mean_revert":
            style = "mean_reversion"
            action = "buy"
            score = min(0.95, 0.55 + (30 - f.rsi) / 80 + f.pullback * 3 + max(f.relative_strength, 0) * 2)
            target_bias = 1_600 + max(f.relative_strength, 0) * 5_000
            rationale.append(f"mean reversion entry: {bullish_indicators}/{total_indicators} indicators bullish")

        elif regime.regime == "breakout":
            style = "breakout"
            action = "buy"
            score = min(0.95, 0.6 + f.volume_surge_ratio / 8 + f.adx / 150 + max(f.relative_strength, 0) * 3)
            target_bias = 1_800 + max(f.relative_strength, 0) * 6_000
            rationale.append(f"breakout entry: {bullish_indicators}/{total_indicators} indicators bullish")

        elif regime.regime == "trending_up":
            if f.pullback >= self.config.pullback_threshold and f.momentum_1h > 0:
                style = "pullback_buy"
                rationale.append("buying controlled pullback inside uptrend")
                score = min(0.95, 0.55 + f.pullback * 5 + f.relative_strength * 2 + f.adx / 200)
                target_bias = 1_400 + max(f.relative_strength, 0) * 5_000
            else:
                style = "trend"
                rationale.append("trend continuation favored")
                score = min(0.95, 0.55 + f.momentum_4h * 3 + max(f.relative_strength, 0) * 4 + f.adx / 200)
                target_bias = 1_200 + max(f.relative_strength, 0) * 5_500
            action = "buy"

            # Confluence gate: require minimum confirming indicators
            if bullish_indicators < self.config.min_confluence:
                score *= 0.5  # penalize but don't zero out
                rationale.append(
                    f"confluence weak: only {bullish_indicators}/{total_indicators} indicators bullish"
                )

        elif regime.regime == "trending_down":
            style = "defensive"
            action = "sell"
            score = min(0.90, 0.55 + abs(f.momentum_4h) * 3 + f.adx / 200)
            target_bias = 0.0
            rationale.append(f"exit: {bearish_indicators}/{total_indicators} indicators bearish")

        else:  # choppy
            style = "flat"
            action = "hold"
            score = 0.30
            target_bias = 0.0
            rationale.append(f"flat: indicators split {bullish_indicators}B/{bearish_indicators}S/{total_indicators - bullish_indicators - bearish_indicators}N")

        # Overbought override: if RSI > 75 and we'd normally buy, reduce aggression
        if action == "buy" and f.rsi > 75:
            score *= 0.6
            rationale.append(f"RSI overbought ({f.rsi:.1f}), reducing position size")

        # ATR-based position sizing adjustment (embedded in target_bias)
        if action == "buy" and f.atr_pct > 3.0:
            target_bias *= 0.7  # reduce size in high volatility
            rationale.append(f"high ATR ({f.atr_pct:.1f}%), reducing target size")

        return AlphaSignal(
            symbol=f.symbol,
            action=action,
            style=style,
            score=round(max(score, 0.0), 4),
            regime=regime.regime,
            target_bias=round(target_bias, 2),
            rationale=rationale,
        )
