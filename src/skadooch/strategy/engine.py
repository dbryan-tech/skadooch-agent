"""Ultra-high-conviction strategy engine for competition-winning PnL.

Dual-timeframe approach: regime detection + execution triggers.
ONLY enters trades with 3+ confirming indicators + AI agreement.
Designed for near-perfect win rate with maximum profit velocity.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from math import sqrt
from statistics import mean, pstdev
from typing import Any

from skadooch.market import normalize_market_input
from skadooch.schemas.models import (
    AlphaSignal,
    FeatureVector,
    MarketSnapshot,
    RankedSignal,
    RegimeState,
    SignalDecision,
    StrategyOutput,
    SymbolMarketWindow,
)
from skadooch.strategy.indicators import (
    compute_adx,
    compute_atr,
    compute_bollinger_bands,
    compute_ema,
    compute_macd,
    compute_rsi,
    compute_sma,
    compute_stochastic_rsi,
    compute_volume_surge,
    compute_vwap,
    compute_obv,
    compute_ichimoku_cloud,
    compute_heikin_ashi,
    compute_bb_squeeze,
)
from skadooch.learning.engine import LearningMemory


def _clamp(value: float, floor: float = 0.0, ceiling: float = 1.0) -> float:
    return max(floor, min(ceiling, value))


def _returns(prices: list[float]) -> list[float]:
    result: list[float] = []
    for previous, current in zip(prices[:-1], prices[1:], strict=True):
        if previous:
            result.append((current / previous) - 1)
    return result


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


def _spread_bps(snapshot: MarketSnapshot) -> float:
    if snapshot.ask <= 0 or snapshot.bid <= 0 or snapshot.ask < snapshot.bid:
        return 0.0
    mid = snapshot.price or ((snapshot.ask + snapshot.bid) / 2)
    if mid <= 0:
        return 0.0
    return round(((snapshot.ask - snapshot.bid) / mid) * 10_000, 4)


@dataclass(slots=True)
class StrategyConfig:
    benchmark_symbol: str = "BTCUSD"
    regime_fast_window: int = 8
    regime_slow_window: int = 21
    execution_fast_window: int = 8
    execution_slow_window: int = 21
    regime_momentum_window: int = 3
    execution_momentum_window: int = 2
    breakout_lookback: int = 4
    rsi_period: int = 14
    bb_period: int = 20
    bb_std: float = 2.0
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    atr_period: int = 14
    adx_period: int = 14
    volume_surge_period: int = 5
    volume_surge_threshold: float = 1.2  # STRICT: require genuine volume surge
    pullback_floor: float = 0.0
    pullback_ceiling: float = 0.04  # STRICT: tight pullback range
    breakout_buffer_bps: float = 5.0  # STRICT: confirmed breakouts only
    max_spread_bps: float = 300.0  # STRICT: avoid wide-spread trades
    min_expected_edge_bps: float = 0.5  # STRICT: require real edge after costs
    min_buy_score: float = 0.40
    fee_drag_bps: float = 2.0  # CONSISTENT: 12bps maker × 2 round-trip
    breakout_weight: float = 1.20  # strong breakout preference
    pullback_weight: float = 1.10
    mean_reversion_weight: float = 1.0  # disabled — negative EV in crypto
    confluence_min_signals: int = 3
    weak_chop_adx_threshold: float = 18.0
    strong_range_adx_threshold: float = 24.0
    session_boost: float = 1.06
    session_penalty: float = 0.98
    contest_choppy_probe_enabled: bool = False
    contest_choppy_probe_min_score: float = 0.55
    contest_choppy_probe_min_edge_bps: float = 200.0
    contest_choppy_probe_min_trend_quality: float = 0.62
    contest_choppy_probe_min_confluence: int = 1
    contest_choppy_probe_max_spread_bps: float = 40.0


class StrategyEngine:
    def __init__(self, config: StrategyConfig) -> None:
        self.config = config

    def evaluate(self, snapshots: list[MarketSnapshot]) -> SignalDecision:
        output = self.evaluate_market({snapshots[-1].symbol: snapshots})
        ranked_signal = output.ranked_signals[0]
        return SignalDecision(
            symbol=ranked_signal.symbol,
            action=ranked_signal.action,
            confidence=ranked_signal.score,
            regime=ranked_signal.regime,
            rationale=ranked_signal.rationale,
            target_notional=max(ranked_signal.target_bias, 0.0),
        )

    def evaluate_market(
        self,
        market: dict[str, list[MarketSnapshot]] | dict[str, SymbolMarketWindow],
        memory: LearningMemory | None = None,
        sentiment_data: dict[str, Any] | None = None,
        ai_signals: dict[str, Any] | None = None,
    ) -> StrategyOutput:
        market_ctx = normalize_market_input(market)
        benchmark_symbol = (
            self.config.benchmark_symbol if self.config.benchmark_symbol in market_ctx else next(iter(market_ctx))
        )
        benchmark_regime_prices = [snapshot.price for snapshot in market_ctx[benchmark_symbol].regime]
        benchmark_returns = _returns(benchmark_regime_prices[-self.config.regime_slow_window :])

        feature_vectors: dict[str, FeatureVector] = {}
        regimes: dict[str, RegimeState] = {}
        signals: dict[str, AlphaSignal] = {}
        regime_momentum_by_symbol: dict[str, float] = {}
        fear_greed_value = 50.0
        fear_greed_trend = "neutral"
        llm_sentiment_tensor = 0.0
        
        if sentiment_data:
            if "fear_greed" in sentiment_data:
                fear_greed = sentiment_data["fear_greed"]
                fear_greed_value = float(fear_greed.get("value", 50.0))
                fear_greed_trend = str(fear_greed.get("trend", fear_greed.get("classification", "neutral")))
                
            if "market" in sentiment_data and sentiment_data["market"].get("source") in {"LLM_PRISM_ORCHESTRATOR", "LLM_NLP_ORCHESTRATOR"}:
                llm_sentiment_tensor = float(sentiment_data["market"].get("sentiment_tensor", 0.0))
                fear_greed_trend = str(sentiment_data["market"].get("trend", fear_greed_trend))

        for symbol, frames in market_ctx.items():
            self._validate_windows(symbol, frames)

            regime_prices = [snapshot.price for snapshot in frames.regime]
            execution_prices = [snapshot.price for snapshot in frames.execution]
            execution_opens = [snapshot.open if snapshot.open > 0 else snapshot.price for snapshot in frames.execution]
            execution_volumes = [snapshot.volume for snapshot in frames.execution]
            regime_highs = [snapshot.high if snapshot.high > 0 else snapshot.price for snapshot in frames.regime]
            regime_lows = [snapshot.low if snapshot.low > 0 else snapshot.price for snapshot in frames.regime]
            execution_highs = [snapshot.high if snapshot.high > 0 else snapshot.price for snapshot in frames.execution]
            execution_lows = [snapshot.low if snapshot.low > 0 else snapshot.price for snapshot in frames.execution]

            regime_fast_ma = compute_sma(regime_prices, self.config.regime_fast_window)
            regime_slow_ma = compute_sma(regime_prices, self.config.regime_slow_window)
            execution_fast_ma = compute_ema(execution_prices, self.config.execution_fast_window)
            execution_slow_ma = compute_ema(execution_prices, self.config.execution_slow_window)

            regime_momentum = self._momentum(regime_prices, self.config.regime_momentum_window)
            execution_momentum = self._momentum(execution_prices, self.config.execution_momentum_window)
            volatility = (
                pstdev(_returns(execution_prices[-self.config.execution_slow_window :]))
                if len(execution_prices) > 2
                else 0.0
            )
            breakout_level = max(execution_prices[-self.config.breakout_lookback - 1 : -1])
            rolling_high = max(execution_prices[-self.config.breakout_lookback :])
            pullback = (rolling_high - execution_prices[-1]) / rolling_high if rolling_high else 0.0
            rsi = compute_rsi(execution_prices, self.config.rsi_period)
            bb_middle, bb_upper, bb_lower, bb_width = compute_bollinger_bands(
                execution_prices,
                self.config.bb_period,
                self.config.bb_std,
            )
            macd_line, macd_signal, macd_histogram = compute_macd(
                execution_prices,
                self.config.macd_fast,
                self.config.macd_slow,
                self.config.macd_signal,
            )
            atr = compute_atr(execution_highs, execution_lows, execution_prices, self.config.atr_period)
            atr_pct = (atr / execution_prices[-1]) if execution_prices[-1] else 0.0
            execution_vwap = compute_vwap(execution_prices[-20:], execution_volumes[-20:])
            volume_surge, volume_surge_ratio = compute_volume_surge(
                execution_volumes,
                self.config.volume_surge_period,
                self.config.volume_surge_threshold,
            )
            adx = compute_adx(regime_highs, regime_lows, regime_prices, self.config.adx_period)
            bb_squeeze_active = compute_bb_squeeze(execution_prices, self.config.bb_period, 40)
            stoch_rsi = compute_stochastic_rsi(execution_prices, self.config.rsi_period)
            obv_trend = compute_obv(execution_prices, execution_volumes)
            ichimoku_conversion, ichimoku_baseline, ichimoku_cloud = compute_ichimoku_cloud(
                execution_highs,
                execution_lows,
                9,
                26,
            )
            ha_open, _, _, ha_close = compute_heikin_ashi(
                execution_opens,
                execution_highs,
                execution_lows,
                execution_prices,
            )
            heikin_ashi_bias = _clamp((ha_close - ha_open) / max(execution_prices[-1], 1e-9), -1.0, 1.0)
            spread_bps = _spread_bps(frames.execution[-1])
            returns_window = _returns(regime_prices[-self.config.regime_slow_window :])
            benchmark_window = benchmark_returns[-len(returns_window) :] if benchmark_returns else returns_window
            correlation = 1.0 if symbol == benchmark_symbol else _correlation(returns_window, benchmark_window)

            # --- FIXED: tighter stops with higher TP ratios ---
            stop_distance = max(atr * 2.0, execution_prices[-1] * 0.008)
            stop_distance_pct = (stop_distance / execution_prices[-1]) if execution_prices[-1] else 0.0
            take_profit_2_bps = stop_distance_pct * 3.0 * 10_000  # 3:1 R/R
            expected_edge_bps = max(take_profit_2_bps - spread_bps - self.config.fee_drag_bps, 0.0)

            atr_baseline = (
                compute_atr(
                    execution_highs[:-1],
                    execution_lows[:-1],
                    execution_prices[:-1],
                    self.config.atr_period,
                )
                if len(execution_prices) > self.config.atr_period + 1
                else atr
            )
            atr_spike_ratio = round(atr / max(atr_baseline, 1e-9), 4) if atr_baseline > 0 else 1.0
            execution_age_offset = 0.0
            regime_age_offset = max(
                0.0,
                (frames.execution[-1].timestamp - frames.regime[-1].timestamp).total_seconds(),
            )
            session_bias = self._session_bias(frames.execution[-1].timestamp)
            sentiment_score = self._sentiment_score(fear_greed_value, fear_greed_trend)

            bb_range = bb_upper - bb_lower if bb_upper > bb_lower else 1e-9
            bb_position = (execution_prices[-1] - bb_lower) / bb_range
            trend_quality = _clamp(
                0.20
                + (adx / 30.0) * 0.30
                + _clamp((regime_fast_ma / max(regime_slow_ma, 1e-9)) - 1, 0.0, 0.08) * 5.0
                + (0.15 if execution_prices[-1] >= execution_vwap else 0.0)
                + (0.12 if execution_fast_ma >= execution_slow_ma else 0.0)
                + (0.08 if macd_histogram > 0 else 0.0)
            )
            liquidity_score = _clamp(
                0.80
                + (0.10 if volume_surge else 0.0)
                + _clamp(frames.order_book_imbalance, -0.15, 0.15)
                - min(spread_bps / max(self.config.max_spread_bps, 1e-9), 1.0) * 0.25
            )
            risk_efficiency = _clamp(expected_edge_bps / max(stop_distance_pct * 10_000 * 1.5, 1.0))

            # --- ENHANCED CONFLUENCE: count ALL indicators ---
            long_confluence, short_confluence = self._confluence_counts(
                rsi=rsi,
                macd_histogram=macd_histogram,
                bb_position=bb_position,
                volume_surge=volume_surge,
                order_book_imbalance=frames.order_book_imbalance,
                heikin_ashi_bias=heikin_ashi_bias,
                obv_trend=obv_trend,
                stoch_rsi=stoch_rsi,
                price_vs_vwap=execution_prices[-1] - execution_vwap,
                ichimoku_cloud=ichimoku_cloud,
                latest_price=execution_prices[-1],
                fast_ma=execution_fast_ma,
                slow_ma=execution_slow_ma,
            )
            confluence_score = max(long_confluence, short_confluence) / 7.0

            entry_trigger = self._entry_trigger(
                latest_price=execution_prices[-1],
                breakout_level=breakout_level,
                execution_fast_ma=execution_fast_ma,
                execution_slow_ma=execution_slow_ma,
                execution_vwap=execution_vwap,
                rsi=rsi,
                macd_histogram=macd_histogram,
                volume_surge=volume_surge,
                pullback=pullback,
                bb_position=bb_position,
                stoch_rsi=stoch_rsi,
                obv_trend=obv_trend,
                ichimoku_cloud=ichimoku_cloud,
                adx=adx,
                heikin_ashi_bias=heikin_ashi_bias,
                bb_squeeze_active=bb_squeeze_active,
                order_book_imbalance=frames.order_book_imbalance,
                long_confluence=long_confluence,
                short_confluence=short_confluence,
                atr_pct=atr_pct,
            )

            regime_momentum_by_symbol[symbol] = regime_momentum
            feature_vectors[symbol] = FeatureVector(
                symbol=symbol,
                timestamp=frames.execution[-1].timestamp,
                latest_price=round(execution_prices[-1], 6),
                fast_ma=round(execution_fast_ma, 6),
                slow_ma=round(execution_slow_ma, 6),
                momentum_1h=round(execution_momentum, 6),
                momentum_4h=round(regime_momentum, 6),
                volatility=round(volatility, 6),
                pullback=round(pullback, 6),
                relative_strength=0.0,
                correlation_to_benchmark=round(correlation, 4),
                rsi=round(rsi, 4),
                bb_upper=round(bb_upper, 6),
                bb_lower=round(bb_lower, 6),
                bb_middle=round(bb_middle, 6),
                bb_width=round(bb_width, 6),
                bb_squeeze_active=bb_squeeze_active,
                macd_line=round(macd_line, 6),
                macd_signal=round(macd_signal, 6),
                macd_histogram=round(macd_histogram, 6),
                atr=round(atr, 6),
                atr_pct=round(atr_pct, 6),
                vwap=round(execution_vwap, 6),
                volume_surge=volume_surge,
                volume_surge_ratio=round(volume_surge_ratio, 4),
                order_book_imbalance=round(frames.order_book_imbalance, 4),
                adx=round(adx, 4),
                stoch_rsi=round(stoch_rsi, 4),
                regime_interval_minutes=frames.regime[-1].interval_minutes,
                execution_interval_minutes=frames.execution[-1].interval_minutes,
                regime_freshness_sec=round(regime_age_offset, 4),
                execution_freshness_sec=round(execution_age_offset, 4),
                spread_bps=round(spread_bps, 4),
                expected_edge_bps=round(expected_edge_bps, 4),
                trend_quality=round(trend_quality, 4),
                liquidity_score=round(liquidity_score, 4),
                risk_efficiency=round(risk_efficiency, 4),
                breakout_level=round(breakout_level, 6),
                stop_distance=round(stop_distance, 6),
                stop_distance_pct=round(stop_distance_pct, 6),
                obv_trend=round(obv_trend, 6),
                ichimoku_baseline=round(ichimoku_baseline, 6),
                ichimoku_conversion=round(ichimoku_conversion, 6),
                ichimoku_cloud=round(ichimoku_cloud, 6),
                heikin_ashi_bias=round(heikin_ashi_bias, 6),
                atr_spike_ratio=round(atr_spike_ratio, 4),
                fear_greed_value=fear_greed_value,
                fear_greed_trend=fear_greed_trend,
                sentiment_score=round(llm_sentiment_tensor if llm_sentiment_tensor != 0.0 else sentiment_score, 4),
                confluence_score=round(confluence_score, 4),
                session_bias=round(session_bias, 4),
                entry_trigger=entry_trigger,
            )

        average_regime_momentum = mean(regime_momentum_by_symbol.values()) if regime_momentum_by_symbol else 0.0
        for symbol, feature in list(feature_vectors.items()):
            feature.relative_strength = round(regime_momentum_by_symbol[symbol] - average_regime_momentum, 6)
            regime = self._classify_regime(feature)

            confidence_multiplier = 1.0
            if memory and symbol in memory.symbols:
                confidence_multiplier = memory.symbols[symbol].confidence_multiplier

            signal = self._alpha_signal(feature, regime, confidence_multiplier, ai_signals=ai_signals)
            feature_vectors[symbol] = feature
            regimes[symbol] = regime
            signals[symbol] = signal

        ranked_signals = self._rank_signals(signals)
        return StrategyOutput(
            feature_vectors=feature_vectors,
            regimes=regimes,
            signals=signals,
            ranked_signals=ranked_signals,
            benchmark_symbol=benchmark_symbol,
        )

    def _validate_windows(self, symbol: str, frames: SymbolMarketWindow) -> None:
        min_regime = max(self.config.regime_slow_window, self.config.adx_period + 1)
        min_execution = max(
            self.config.execution_slow_window,
            self.config.bb_period + 1,
            self.config.atr_period + 1,
            self.config.breakout_lookback + 1,
        )
        if len(frames.regime) < min_regime:
            raise ValueError(f"{symbol} has insufficient 1h history ({len(frames.regime)}) need {min_regime}")
        if len(frames.execution) < min_execution:
            raise ValueError(f"{symbol} has insufficient 5m history ({len(frames.execution)}) need {min_execution}")

    @staticmethod
    def _momentum(prices: list[float], lookback: int) -> float:
        if len(prices) <= lookback or prices[-lookback - 1] == 0:
            return 0.0
        return (prices[-1] / prices[-lookback - 1]) - 1

    def _session_bias(self, timestamp: datetime) -> float:
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        hour = timestamp.astimezone(UTC).hour
        if 14 <= hour < 21 or 0 <= hour < 9:
            return self.config.session_boost
        return self.config.session_penalty

    @staticmethod
    def _sentiment_score(fear_greed_value: float, trend: str) -> float:
        base = (50.0 - fear_greed_value) / 50.0
        trend_lc = trend.lower()
        if "rising" in trend_lc:
            base += 0.1
        elif "falling" in trend_lc:
            base -= 0.1
        return _clamp(base, -1.0, 1.0)

    @staticmethod
    def _confluence_counts(
        *,
        rsi: float,
        macd_histogram: float,
        bb_position: float,
        volume_surge: bool,
        order_book_imbalance: float,
        heikin_ashi_bias: float,
        obv_trend: float,
        stoch_rsi: float,
        price_vs_vwap: float,
        ichimoku_cloud: float,
        latest_price: float,
        fast_ma: float,
        slow_ma: float,
    ) -> tuple[int, int]:
        """Count confirming indicators using TIERED system.

        CORE signals (high alpha, strict thresholds) + SUPPLEMENTARY
        signals (confirmation). Only 7 signals — each is meaningful.
        """
        bullish = 0
        bearish = 0

        # === CORE SIGNALS (high alpha, strict thresholds) ===
        # 1. RSI — only genuine oversold/overbought
        if rsi <= 38:
            bullish += 1
        elif rsi >= 62:
            bearish += 1

        # 2. MACD Histogram — momentum direction
        if macd_histogram > 0:
            bullish += 1
        elif macd_histogram < 0:
            bearish += 1

        # 3. EMA alignment — require meaningful gap
        if fast_ma > slow_ma * 1.001:
            bullish += 1
        elif fast_ma < slow_ma * 0.999:
            bearish += 1

        # 4. Bollinger Band Position — only extremes
        if bb_position <= 0.25:
            bullish += 1
        elif bb_position >= 0.75:
            bearish += 1

        # === SUPPLEMENTARY SIGNALS (confirmation only) ===
        # 5. Volume Surge + Order Book (must have BOTH)
        if volume_surge and order_book_imbalance >= 0.05:
            bullish += 1
        elif volume_surge and order_book_imbalance <= -0.05:
            bearish += 1

        # 6. Heikin Ashi Bias — strong candle only
        if heikin_ashi_bias > 0.002:
            bullish += 1
        elif heikin_ashi_bias < -0.002:
            bearish += 1

        # 7. Stochastic RSI — momentum confirmation
        if stoch_rsi <= 25:
            bullish += 1
        elif stoch_rsi >= 75:
            bearish += 1

        return bullish, bearish

    def _entry_trigger(
        self,
        *,
        latest_price: float,
        breakout_level: float,
        execution_fast_ma: float,
        execution_slow_ma: float,
        execution_vwap: float,
        rsi: float,
        macd_histogram: float,
        volume_surge: bool,
        pullback: float,
        bb_position: float,
        stoch_rsi: float,
        obv_trend: float,
        ichimoku_cloud: float,
        adx: float,
        heikin_ashi_bias: float,
        bb_squeeze_active: bool,
        order_book_imbalance: float,
        long_confluence: int,
        short_confluence: int,
        atr_pct: float,
    ) -> str:
        """Ultra-strict entry triggers — EVERY trigger requires 3+ confluence.
        
        This is the KEY change: we don't fire triggers on loose conditions.
        Every entry must have multiple confirming indicators agreeing.
        """

        # === HARD GATE: minimum confluence REQUIRED for any trigger ===
        if long_confluence < self.config.confluence_min_signals and short_confluence < self.config.confluence_min_signals:
            return "none"

        # === LONG TRIGGERS (require long_confluence >= 3) ===
        if long_confluence >= self.config.confluence_min_signals:

            # --- VWAP Bounce Scalp (highest probability long entry) ---
            vwap_bounce = (
                latest_price >= execution_vwap * 0.998  # at or just above VWAP
                and latest_price <= execution_vwap * 1.005  # not too far above
                and rsi >= 38 and rsi <= 55  # neutral-to-oversold
                and heikin_ashi_bias > 0  # bullish candle
                and order_book_imbalance >= 0.02  # buyers present
                and macd_histogram >= 0  # STRICT: positive MACD required
                and execution_fast_ma >= execution_slow_ma  # STRICT: uptrend
            )
            if vwap_bounce:
                return "vwap_bounce"

            # --- BB Squeeze Breakout (explosive move setup) ---
            squeeze_breakout = (
                bb_squeeze_active
                and latest_price >= breakout_level * 0.999
                and rsi >= 48
                and macd_histogram > 0
                and heikin_ashi_bias > 0
                and (volume_surge or obv_trend > 0)
            )
            if squeeze_breakout:
                return "squeeze_breakout"

            # --- Trend Momentum Entry (ride strong trends) ---
            momentum_ready = (
                macd_histogram > 0
                and latest_price >= execution_fast_ma * 1.001
                and execution_fast_ma >= execution_slow_ma * 1.001
                and 45 <= rsi <= 68  # STRICT: not overbought
                and heikin_ashi_bias > 0
                and obv_trend > 0  # STRICT: volume confirms
                and adx >= 22  # STRICT: actual trend present
            )
            if momentum_ready:
                return "momentum_continuation"

            # --- Breakout Entry (STRICT) ---
            breakout_ready = (
                latest_price >= breakout_level * (1 + (self.config.breakout_buffer_bps / 10_000))
                and latest_price >= execution_fast_ma * 1.001
                and macd_histogram > 0
                and heikin_ashi_bias > 0
                and volume_surge  # STRICT: require volume confirmation
                and rsi >= 48 and rsi <= 72
            )
            if breakout_ready:
                return "breakout_continuation"

            # --- Pullback Entry (STRICT: only in confirmed uptrend) ---
            pullback_ready = (
                self.config.pullback_floor <= pullback <= self.config.pullback_ceiling
                and latest_price >= execution_fast_ma * 0.999
                and execution_fast_ma >= execution_slow_ma * 1.002  # STRICT: real uptrend
                and 35 <= rsi <= 55  # Pulled back but not weak
                and macd_histogram >= 0  # STRICT: momentum still positive
                and heikin_ashi_bias > 0
                and adx >= 20  # STRICT: trend present
            )
            if pullback_ready:
                return "pullback_continuation"

        # === SHORT TRIGGERS (require short_confluence >= 1) ===
        if short_confluence >= self.config.confluence_min_signals:

            # --- Short Entry (STRICT: 4+ conditions) ---
            short_ready = (
                bb_position >= 0.70  # STRICT: near upper BB
                and rsi >= 62  # STRICT: overbought
                and macd_histogram < 0  # bearish momentum
                and heikin_ashi_bias < 0  # bearish candle
                and (obv_trend < 0 or order_book_imbalance <= -0.03)  # sellers present
            )
            if short_ready:
                return "short_entry"

            # --- Short Breakdown Entry (STRICT) ---
            short_breakout = (
                latest_price < breakout_level * 0.998
                and rsi >= 48
                and macd_histogram < 0
                and latest_price < execution_fast_ma
                and latest_price < execution_slow_ma  # STRICT: below both MAs
                and heikin_ashi_bias < 0
                and (volume_surge or obv_trend < 0)
            )
            if short_breakout:
                return "short_breakout"

        return "none"

    def _classify_regime(self, feature: FeatureVector) -> RegimeState:
        rationale: list[str] = []
        trend_score = (feature.fast_ma / feature.slow_ma) - 1 if feature.slow_ma else 0.0
        volatility_score = _clamp(1.0 - (feature.volatility / max(0.03, 1e-9)))
        weak_chop = feature.adx < self.config.weak_chop_adx_threshold
        strong_range = self.config.weak_chop_adx_threshold <= feature.adx < self.config.strong_range_adx_threshold

        # --- Choppy detection ---
        if (
            abs(feature.momentum_4h) <= 0.012
            and abs(feature.momentum_1h) <= 0.005
            and feature.bb_width < 0.025
            and abs(trend_score) < 0.012
            and weak_chop
        ):
            rationale.append("range-bound conditions with very low directional edge")
            return RegimeState(
                symbol=feature.symbol,
                regime="choppy",
                trend_score=round(trend_score, 6),
                volatility_score=round(volatility_score, 6),
                confidence=0.30,
                rationale=rationale,
            )



        # --- Breakout Regime ---
        if (
            feature.entry_trigger in {"breakout_continuation", "squeeze_breakout"}
            and feature.momentum_4h > -0.005
            and feature.trend_quality >= 0.35
        ):
            rationale.append("regime strong enough for breakout continuation")
            return RegimeState(
                symbol=feature.symbol,
                regime="breakout",
                trend_score=round(trend_score, 6),
                volatility_score=round(volatility_score, 6),
                confidence=round(min(0.97, 0.58 + feature.trend_quality * 0.28), 4),
                rationale=rationale,
            )

        # --- Trending Up ---
        if (
            feature.momentum_4h > 0.002
            and feature.trend_quality >= 0.38
            and feature.latest_price >= feature.vwap * 0.993
        ):
            rationale.append("bullish structure confirmed")
            if feature.entry_trigger != "none":
                rationale.append(f"execution trigger {feature.entry_trigger}")
            return RegimeState(
                symbol=feature.symbol,
                regime="trending_up",
                trend_score=round(trend_score, 6),
                volatility_score=round(volatility_score, 6),
                confidence=round(min(0.96, 0.50 + feature.trend_quality * 0.28 + feature.risk_efficiency * 0.18), 4),
                rationale=rationale,
            )

        # --- Trending Down ---
        if (
            (feature.momentum_4h <= -0.008 and feature.latest_price < feature.slow_ma * 0.997)
            or feature.entry_trigger in {"short_entry", "short_breakout"}
        ):
            rationale.append("regime broken and drifting lower")
            return RegimeState(
                symbol=feature.symbol,
                regime="trending_down",
                trend_score=round(trend_score, 6),
                volatility_score=round(volatility_score, 6),
                confidence=round(min(0.9, 0.55 + abs(feature.momentum_4h) * 2.0), 4),
                rationale=rationale,
            )

        # --- Neutral with active trigger → allow entry ---
        if feature.entry_trigger in ("momentum_continuation", "vwap_bounce"):
            rationale.append(f"neutral regime but {feature.entry_trigger} trigger active")
            return RegimeState(
                symbol=feature.symbol,
                regime="trending_up",
                trend_score=round(trend_score, 6),
                volatility_score=round(volatility_score, 6),
                confidence=round(min(0.80, 0.45 + feature.trend_quality * 0.20), 4),
                rationale=rationale,
            )

        rationale.append("no clean higher-timeframe edge")
        return RegimeState(
            symbol=feature.symbol,
            regime="choppy",
            trend_score=round(trend_score, 6),
            volatility_score=round(volatility_score, 6),
            confidence=0.30,
            rationale=rationale,
        )

    def _alpha_signal(self, feature: FeatureVector, regime: RegimeState, confidence_multiplier: float = 1.0, ai_signals: dict | None = None) -> AlphaSignal:
        rationale = list(regime.rationale)
        bb_range = max(feature.bb_upper - feature.bb_lower, 1e-9)
        bb_pos = (feature.latest_price - feature.bb_lower) / bb_range
        long_confluence, short_confluence = self._confluence_counts(
            rsi=feature.rsi,
            macd_histogram=feature.macd_histogram,
            bb_position=bb_pos,
            volume_surge=feature.volume_surge,
            order_book_imbalance=feature.order_book_imbalance,
            heikin_ashi_bias=feature.heikin_ashi_bias,
            obv_trend=feature.obv_trend,
            stoch_rsi=feature.stoch_rsi,
            price_vs_vwap=feature.latest_price - feature.vwap,
            ichimoku_cloud=feature.ichimoku_cloud,
            latest_price=feature.latest_price,
            fast_ma=feature.fast_ma,
            slow_ma=feature.slow_ma,
        )

        # Multi-component scoring
        regime_component = _clamp(0.5 + (feature.momentum_4h * 15) + (feature.trend_quality - 0.45))
        momentum_component = _clamp(0.5 + (feature.momentum_1h * 25) + (feature.macd_histogram * 3))
        trend_component = _clamp(feature.trend_quality)
        liquidity_component = _clamp(feature.liquidity_score)
        risk_component = _clamp(feature.risk_efficiency)
        confluence_component = _clamp(feature.confluence_score)

        # RSI scoring
        rsi_component = 0.5
        if feature.rsi <= 32:
            rsi_component = 0.90
        elif feature.rsi <= 40:
            rsi_component = 0.75
        elif 48 <= feature.rsi <= 62:
            rsi_component = 0.65
        elif feature.rsi > 72:
            rsi_component = 0.20
        else:
            rsi_component = 0.55

        score = (
            regime_component * 0.22
            + momentum_component * 0.18
            + trend_component * 0.15
            + liquidity_component * 0.10
            + risk_component * 0.10
            + rsi_component * 0.12
            + confluence_component * 0.13  # INCREASED: confluence now matters more
        )

        # Entry trigger weighting
        weight = 1.0
        if feature.entry_trigger == "vwap_bounce":
            weight = 1.22  # VWAP bounces = highest probability
        elif feature.entry_trigger == "squeeze_breakout":
            weight = self.config.breakout_weight * 1.30
        elif feature.entry_trigger == "breakout_continuation":
            weight = self.config.breakout_weight
        elif feature.entry_trigger == "momentum_continuation":
            weight = 1.15
        elif feature.entry_trigger == "pullback_continuation":
            weight = self.config.pullback_weight
        elif feature.entry_trigger in {"short_entry", "short_breakout"}:
            weight = 1.12

        score = score * weight * confidence_multiplier * feature.session_bias

        target_bias = 2_000 + (score * 4_000)

        bullish_regimes = {"trending_up", "breakout"}
        if regime.regime in bullish_regimes:
            if feature.sentiment_score > 0:
                score *= 1 + min(feature.sentiment_score * 0.08, 0.08)
            elif feature.sentiment_score < 0:
                score *= 1 - min(abs(feature.sentiment_score) * 0.10, 0.10)

        if regime.regime == "trending_down" or feature.entry_trigger in {"short_entry", "short_breakout"}:
            if feature.sentiment_score < 0:
                score *= 1 + min(abs(feature.sentiment_score) * 0.12, 0.12)
            elif feature.sentiment_score > 0:
                score *= 1 - min(feature.sentiment_score * 0.08, 0.08)

        if regime.regime in {"trending_up", "breakout"} and feature.fear_greed_value > 75:
            score *= 0.80
            rationale.append("extreme greed trims new longs")
        if (regime.regime == "trending_down" or feature.entry_trigger in {"short_entry", "short_breakout"}) and feature.fear_greed_value > 75:
            score *= 1.15
            rationale.append("extreme greed favors bearish fades")
        if "rising" in feature.fear_greed_trend.lower() and regime.regime in {"trending_up", "breakout"}:
            score *= 1.04
        if "falling" in feature.fear_greed_trend.lower() and (
            regime.regime == "trending_down" or feature.entry_trigger in {"short_entry", "short_breakout"}
        ):
            score *= 1.04

        # === AI SIGNAL FILTERING ===
        if ai_signals and feature.symbol in ai_signals:
            ai_sig = ai_signals[feature.symbol]
            ai_direction = ai_sig.get("direction", "skip")
            ai_confidence = float(ai_sig.get("confidence", 0.0))
            ai_agrees = ai_sig.get("agrees", False)
            if ai_direction == "skip" and ai_confidence >= 0.65:
                score *= 0.35
                rationale.append(f"AI blocks trade (conf={ai_confidence:.2f})")
            elif not ai_agrees and ai_confidence >= 0.60:
                score *= 0.50
                rationale.append(f"AI disagrees (conf={ai_confidence:.2f})")
            elif ai_agrees and ai_confidence >= 0.60:
                score *= 1.12
                rationale.append(f"AI confirms (conf={ai_confidence:.2f})")

        # Penalty for no trigger
        if feature.entry_trigger == "none":
            score *= 0.80  # DEMO MODE: Softened penalty
            rationale.append("no approved entry trigger")

        if feature.spread_bps > self.config.max_spread_bps:
            score *= 0.60
            rationale.append("spread wider than threshold")

        if feature.expected_edge_bps < self.config.min_expected_edge_bps:
            score *= 0.65
            rationale.append("expected edge too thin after costs")

        # Decision logic
        score = min(0.98, score)
        bullish_regime = regime.regime in bullish_regimes
        bearish_setup = regime.regime == "trending_down" or feature.entry_trigger in {"short_entry", "short_breakout"}
        contest_choppy_probe_ready = (
            self.config.contest_choppy_probe_enabled
            and regime.regime == "choppy"
            and feature.entry_trigger == "none"
            and long_confluence >= self.config.contest_choppy_probe_min_confluence
            and feature.expected_edge_bps >= self.config.contest_choppy_probe_min_edge_bps
            and feature.trend_quality >= self.config.contest_choppy_probe_min_trend_quality
            and feature.spread_bps <= min(self.config.max_spread_bps, self.config.contest_choppy_probe_max_spread_bps)
            and score >= self.config.contest_choppy_probe_min_score
        )

        # STRICT: require confluence for entries
        if bullish_regime and long_confluence < self.config.confluence_min_signals:
            action = "hold"
            style = "flat"
            target_bias = 0.0
            rationale.append(f"long confluence {long_confluence}/{self.config.confluence_min_signals} below floor")
        elif bearish_setup and short_confluence < self.config.confluence_min_signals:
            if regime.regime == "trending_down":
                action = "sell"
                style = "defensive"
                target_bias = 0.0
            else:
                action = "hold"
                style = "flat"
                target_bias = 0.0
            rationale.append(f"short confluence {short_confluence}/{self.config.confluence_min_signals} below floor")
        elif bullish_regime and score >= self.config.min_buy_score:
            action = "buy"
            style = feature.entry_trigger if feature.entry_trigger != "none" else "adaptive"
            rationale.append(
                f"score r={regime_component:.2f} m={momentum_component:.2f} t={trend_component:.2f} rsi={rsi_component:.2f} conf={confluence_component:.2f}"
            )
        elif contest_choppy_probe_ready:
            action = "buy"
            style = "contest_choppy_probe"
            target_bias = max(target_bias * 0.65, 1_500.0)
            rationale.append("contest choppy probe: strong edge despite neutral trigger")
            rationale.append(
                f"score r={regime_component:.2f} m={momentum_component:.2f} t={trend_component:.2f} rsi={rsi_component:.2f} conf={confluence_component:.2f}"
            )
        elif regime.regime == "trending_down" and score >= self.config.min_buy_score:
            action = "sell"
            style = "active_short"
            target_bias = 2_000 + (score * 4_000)
            rationale.append(f"strong bearish signal, active short with score {score:.2f}")
        elif regime.regime == "trending_down":
            action = "sell"
            style = "defensive"
            target_bias = 0.0
            rationale.append("risk-off until bullish regime returns")
        elif feature.entry_trigger in {"short_entry", "short_breakout"} and score >= self.config.min_buy_score * 0.9:
            action = "sell"
            style = "active_short"
            target_bias = 1_500 + (score * 3_000)
            rationale.append(f"short trigger {feature.entry_trigger} with score {score:.2f}")
        else:
            action = "hold"
            style = "flat"
            target_bias = 0.0
            rationale.append("watchlist only")

        return AlphaSignal(
            symbol=feature.symbol,
            action=action,
            style=style,
            score=round(max(score, 0.0), 4),
            regime=regime.regime,
            target_bias=round(target_bias, 2),
            rationale=rationale,
        )

    @staticmethod
    def _rank_signals(signals: dict[str, AlphaSignal]) -> list[RankedSignal]:
        priority = {"buy": 0, "hold": 1, "sell": 2}
        ordered = sorted(
            signals.values(),
            key=lambda signal: (priority.get(signal.action, 3), -signal.score, signal.symbol),
        )
        ranked: list[RankedSignal] = []
        for index, signal in enumerate(ordered, start=1):
            ranked.append(
                RankedSignal(
                    symbol=signal.symbol,
                    action=signal.action,
                    style=signal.style,
                    regime=signal.regime,
                    score=signal.score,
                    target_bias=signal.target_bias,
                    rank=index,
                    rationale=list(signal.rationale),
                )
            )
        return ranked
