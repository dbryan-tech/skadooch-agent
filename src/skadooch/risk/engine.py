from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, time as dt_time, timedelta

from skadooch.schemas.models import (
    FeatureVector,
    PortfolioAssessment,
    PortfolioRiskState,
    PortfolioTarget,
    RankedSignal,
    StrategyOutput,
)

logger = logging.getLogger("skadooch.risk")


@dataclass(slots=True)
class ContestEquityBand:
    equity_floor: float
    risk_pct: float
    notional_cap_multiple: float
    label: str = ""


@dataclass(slots=True)
class ContestThrottleBand:
    threshold_pct: float
    risk_scalar: float
    max_new_positions: int | None = None
    block_new_entries: bool = False
    force_flatten: bool = False
    reason: str = ""


@dataclass(slots=True)
class ContestProfitLockBand:
    realized_pnl_pct: float
    risk_scalar: float
    top_rank_only: bool = False
    reason: str = ""


@dataclass(slots=True)
class RiskConfig:
    profile: str = "default"
    max_position_notional: float = 10_000_000.0  # Allow massive notional due to 1000x leverage
    risk_per_trade: float = 0.05
    daily_loss_limit_pct: float = 0.90  # 90%
    min_signal_score: float = 0.35  # lower floor to enter trades FASTER
    min_expected_edge_bps: float = 0.5  # DEMO MODE: allow anything
    max_spread_bps: float = 500.0  # DEMO MODE
    execution_stale_after_seconds: float = 180.0
    regime_stale_after_seconds: float = 900.0
    stale_position_timeout_minutes: int = 240  # EXTENDED: Only timeout extremely stale
    stale_after_minutes: int | None = None
    total_exposure_cap: float = 1.0  # 100% ALL IN
    max_symbol_weight: float = 1.0   # 100% ALL IN per symbol
    max_major_weight: float = 1.0
    max_positions: int = 15
    drawdown_kill_switch_pct: float = 0.95  # 95% draw down allowance
    drawdown_reduce_pct: float = 0.60
    drawdown_defensive_pct: float = 0.80
    cooldown_cycles: int = 10  # LONGER: 100 seconds pause after loss
    # --- REALISTIC R/R for crypto volatility ---
    atr_stop_multiple: float = 2.0  # WIDER: 2.0x ATR avoids noise wicks
    trailing_atr_multiple: float = 1.5  # WIDER: 1.5x ATR trail
    take_profit_1_multiple: float = 1.5
    take_profit_2_multiple: float = 3.0
    min_stop_pct: float = 0.008  # 0.8% minimum stop floor
    allow_live: bool = False
    max_short_exposure: float = 0.30
    daily_loss_reset_hour: int = 0
    volatility_spike_threshold: float = 3.0
    volatility_pause_minutes: int = 10
    correlation_penalty_start: float = 0.65
    max_positions_per_regime: int = 4
    notional_multiplier: float = 1.0
    # Profit-lock ratchet thresholds
    breakeven_lock_r_multiple: float = 0.8  # FAST: breakeven as soon as +0.8R
    profit_lock_r_multiple: float = 2.5
    profit_lock_pct: float = 0.50
    # --- Multi-tier profit waterfall (ABOVE fee breakeven) ---
    micro_scalp_pct: float = 0.0003  # 3bps scalp just to show it
    micro_scalp_portion: float = 0.60  # Take 60% quickly
    tier2_profit_pct: float = 0.0010  # 10bps
    tier2_portion: float = 0.40
    tier3_profit_pct: float = 0.010  # 1% — runner territory
    tier3_trail_pct: float = 0.002
    # --- Fee-aware profit targets ---
    per_trade_profit_pct: float = 0.001
    per_trade_profit_min_usd: float = 8.0
    per_trade_profit_fee_buffer_bps: float = 24.0
    profit_take_cooldown_cycles: int = 0
    profit_take_signal_override_score: float = 0.50
    # --- Consecutive loss circuit breaker ---
    consecutive_loss_max: int = 3  # TIGHTER: pause after 3 losses
    consecutive_loss_pause_minutes: int = 15
    # --- Position age guard ---
    min_position_age_minutes: float = 1.5
    # --- Win-streak sizing ---
    win_streak_threshold: int = 3
    win_streak_boost: float = 1.20
    loss_size_penalty: float = 0.70
    loss_penalty_cycles: int = 2
    # --- Time-decay exit (REALISTIC for crypto) ---
    time_decay_minutes: float = 20.0  # 20 minutes, not 5
    time_decay_min_move_pct: float = 0.0005  # 0.05% — only exit truly flat
    contest_active_symbol_cap: int = 0
    contest_equity_bands: list[ContestEquityBand] = field(default_factory=list)
    contest_drawdown_reduce_bands: list[ContestThrottleBand] = field(default_factory=list)
    contest_profit_lock_bands: list[ContestProfitLockBand] = field(default_factory=list)
    contest_force_flat_time_utc: str | None = None
    contest_friday_force_flat_time_utc: str | None = None
    contest_intraday_only: bool = False

    def __post_init__(self) -> None:
        if self.stale_after_minutes is not None:
            self.execution_stale_after_seconds = self.stale_after_minutes * 60
            self.regime_stale_after_seconds = self.stale_after_minutes * 60
            self.stale_position_timeout_minutes = self.stale_after_minutes
        self.contest_equity_bands.sort(key=lambda band: band.equity_floor)
        self.contest_drawdown_reduce_bands.sort(key=lambda band: band.threshold_pct)
        self.contest_profit_lock_bands.sort(key=lambda band: band.realized_pnl_pct)


@dataclass(slots=True)
class PortfolioState:
    cash: float
    equity: float
    starting_equity: float | None = None
    peak_equity: float | None = None
    realized_pnl: float = 0.0
    day_pnl: float = 0.0
    total_pnl: float = 0.0
    positions: dict[str, float] = field(default_factory=dict)
    position_costs: dict[str, float] = field(default_factory=dict)
    position_meta: dict[str, dict] = field(default_factory=dict)
    consecutive_win_cycles: int = 0
    consecutive_loss_cycles: int = 0
    cooldown_remaining_cycles: int = 0
    volatility_pause_until: str | None = None
    session_started_at: str | None = None
    profit_target: float = 0.0
    contest_state: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.starting_equity is None:
            self.starting_equity = self.equity
        if self.peak_equity is None:
            self.peak_equity = max(self.equity, self.starting_equity)
        if not self.total_pnl:
            baseline = self.starting_equity or self.equity
            self.total_pnl = round(self.equity - baseline, 2)
        if self.session_started_at is None:
            self.session_started_at = datetime.now(UTC).isoformat()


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
        if not strategy_output.feature_vectors:
            return PortfolioAssessment(
                risk_state=PortfolioRiskState(
                    approved=False,
                    kill_switch_active=False,
                    cooldown_active=False,
                    daily_loss_stop=False,
                    drawdown=0.0,
                    total_target_weight=0.0,
                    total_target_notional=0.0,
                    live_allowed=mode != "live" or self.config.allow_live,
                    block_new_entries=True,
                    reasons=["no feature vectors available"],
                )
            )

        if evaluated_at is None:
            evaluated_at = max(feature.timestamp for feature in strategy_output.feature_vectors.values())

        execution_age_seconds = max(
            0.0,
            max(
                (evaluated_at - feature.timestamp).total_seconds() + feature.execution_freshness_sec
                for feature in strategy_output.feature_vectors.values()
            ),
        )
        regime_age_seconds = max(
            0.0,
            max(
                (evaluated_at - feature.timestamp).total_seconds() + feature.regime_freshness_sec
                for feature in strategy_output.feature_vectors.values()
            ),
        )
        execution_stale = execution_age_seconds > self.config.execution_stale_after_seconds
        regime_stale = regime_age_seconds > self.config.regime_stale_after_seconds
        if execution_stale:
            reasons.append("execution market data stale")
        if regime_stale:
            reasons.append("regime market data stale")

        baseline = state.starting_equity or state.equity
        if evaluated_at is not None:
            current_hour = evaluated_at.hour
            if current_hour == self.config.daily_loss_reset_hour and abs(state.day_pnl) > 0:
                state.day_pnl = 0.0
        daily_loss_pct = abs(min(state.day_pnl, 0.0)) / baseline if baseline else 0.0
        daily_loss_stop = daily_loss_pct >= self.config.daily_loss_limit_pct
        if daily_loss_stop:
            reasons.append("daily loss stop reached")

        peak_equity = state.peak_equity or state.equity or baseline
        drawdown = max(0.0, (peak_equity - state.equity) / peak_equity) if peak_equity else 0.0
        kill_switch_active = drawdown >= self.config.drawdown_kill_switch_pct
        if kill_switch_active:
            reasons.append("drawdown kill switch active")

        # Graduated Drawdown Response
        drawdown_size_scalar = 1.0
        drawdown_regime_filter: set[str] | None = None
        if drawdown >= self.config.drawdown_defensive_pct and not kill_switch_active:
            drawdown_size_scalar = 0.25
            drawdown_regime_filter = {"mean_reversion", "mean_reverting_choppy"}
            reasons.append(f"drawdown {drawdown:.1%} — defensive mode (MR only, 25% size)")
        elif drawdown >= self.config.drawdown_reduce_pct:
            drawdown_size_scalar = 0.50
            reasons.append(f"drawdown {drawdown:.1%} — reduced sizing (50%)")

        cooldown_active = state.cooldown_remaining_cycles > 0
        if cooldown_active:
            reasons.append("cooldown active after recent losses")

        volatility_pause_active = False
        pause_until_dt: datetime | None = None
        if state.volatility_pause_until:
            try:
                pause_until_dt = datetime.fromisoformat(state.volatility_pause_until)
                if pause_until_dt.tzinfo is None:
                    pause_until_dt = pause_until_dt.replace(tzinfo=UTC)
            except ValueError:
                pause_until_dt = None
                state.volatility_pause_until = None

        if pause_until_dt and evaluated_at < pause_until_dt:
            volatility_pause_active = True
            reasons.append("volatility spike pause active")

        spike_detected = any(
            feature.atr_spike_ratio >= self.config.volatility_spike_threshold
            for feature in strategy_output.feature_vectors.values()
        )
        if spike_detected:
            pause_until_dt = evaluated_at + timedelta(minutes=self.config.volatility_pause_minutes)
            state.volatility_pause_until = pause_until_dt.isoformat()
            volatility_pause_active = True
            if "volatility spike pause active" not in reasons:
                reasons.append("volatility spike pause active")
        elif pause_until_dt and evaluated_at >= pause_until_dt:
            state.volatility_pause_until = None

        live_allowed = mode != "live" or self.config.allow_live
        if not live_allowed:
            reasons.append("live trading disabled")

        contest_state = self.describe_contest_state(state, evaluated_at, drawdown=drawdown)
        if contest_state:
            contest_reasons = list(contest_state.get("throttle_reasons", []))
            for contest_reason in contest_reasons:
                if contest_reason not in reasons:
                    reasons.append(contest_reason)
            if bool(contest_state.get("force_flatten", False)):
                kill_switch_active = True

        exit_targets = self._build_exit_targets(
            strategy_output=strategy_output,
            state=state,
            evaluated_at=evaluated_at,
            force_flatten=kill_switch_active or daily_loss_stop or bool(contest_state.get("force_flatten", False)),
            contest_state=contest_state or None,
        )
        exiting_long_symbols = {
            target.symbol
            for target in exit_targets
            if target.side == "sell" and state.positions.get(target.symbol, 0.0) > 0
        }
        exiting_short_symbols = {
            target.symbol
            for target in exit_targets
            if target.side == "buy" and state.positions.get(target.symbol, 0.0) < 0
        }

        ranked_signals = [self._clone_ranked_signal(signal) for signal in strategy_output.ranked_signals]
        entry_targets: list[PortfolioTarget] = []
        total_target_weight = 0.0
        total_target_notional = 0.0
        total_short_weight = 0.0
        consecutive_loss_breaker = state.consecutive_loss_cycles >= self.config.consecutive_loss_max
        if consecutive_loss_breaker:
            reasons.append(f"consecutive loss circuit breaker ({state.consecutive_loss_cycles} losses)")

        block_new_entries = (
            execution_stale
            or regime_stale
            or kill_switch_active
            or daily_loss_stop
            or volatility_pause_active
            or not live_allowed
            or consecutive_loss_breaker
            or cooldown_active
        )
        if contest_state and bool(contest_state.get("block_new_entries", False)):
            block_new_entries = True
        block_reason = reasons[0] if reasons else "entry blocked"

        # --- Win-streak sizing boost ---
        win_streak_scalar = 1.0
        if state.consecutive_win_cycles >= self.config.win_streak_threshold:
            win_streak_scalar = self.config.win_streak_boost
            reasons.append(f"win-streak boost active ({state.consecutive_win_cycles} wins)")

        if contest_state:
            entry_targets, total_target_weight, total_target_notional = self._build_contest_entry_targets(
                strategy_output=strategy_output,
                state=state,
                ranked_signals=ranked_signals,
                exit_targets=exit_targets,
                block_new_entries=block_new_entries,
                block_reason=block_reason,
                contest_state=contest_state,
                evaluated_at=evaluated_at,
            )
            targets = exit_targets + entry_targets
            approved = bool(targets)
            if not targets and not reasons:
                reasons.append("portfolio already aligned with target exposure")
            state.contest_state = {
                key: value for key, value in contest_state.items() if not str(key).startswith("_")
            }
            return PortfolioAssessment(
                risk_state=PortfolioRiskState(
                    approved=approved,
                    kill_switch_active=kill_switch_active,
                    cooldown_active=cooldown_active,
                    daily_loss_stop=daily_loss_stop,
                    drawdown=round(drawdown, 4),
                    total_target_weight=round(total_target_weight, 4),
                    total_target_notional=round(total_target_notional, 2),
                    live_allowed=live_allowed,
                    block_new_entries=block_new_entries,
                    reasons=reasons,
                ),
                targets=targets,
                ranked_signals=ranked_signals,
            )

        buy_rank = 0
        for signal in [item for item in ranked_signals if item.action == "buy"]:
            feature = strategy_output.feature_vectors[signal.symbol]
            buy_rank += 1
            if signal.score < self.config.min_signal_score:
                signal.reject_reason = f"score {signal.score:.3f} below {self.config.min_signal_score}"
                continue
            if feature.spread_bps > self.config.max_spread_bps:
                signal.reject_reason = "spread too wide"
                continue
            if feature.expected_edge_bps < self.config.min_expected_edge_bps:
                signal.reject_reason = "expected edge below floor"
                continue
            if block_new_entries:
                cooldown_only = cooldown_active and not execution_stale and not regime_stale and not kill_switch_active and not daily_loss_stop and not volatility_pause_active and not consecutive_loss_breaker and live_allowed
                if cooldown_only and signal.score >= self.config.profit_take_signal_override_score:
                    reasons.append(f"cooldown overridden — high conviction score {signal.score:.2f}")
                else:
                    signal.reject_reason = block_reason
                    continue
            if buy_rank > self.config.max_positions:
                signal.reject_reason = "outside max positions"
                continue
            if state.positions.get(signal.symbol, 0.0) > 0:
                signal.accepted = True
                signal.reject_reason = None
                continue
            if exiting_short_symbols and state.positions.get(signal.symbol, 0.0) == 0:
                signal.reject_reason = "short exits pending - no same-cycle flip"
                continue

            target_weight = self._target_weight(signal, feature, state)
            target_weight = round(target_weight * drawdown_size_scalar * win_streak_scalar, 4)
            if drawdown_regime_filter and signal.regime not in drawdown_regime_filter:
                signal.reject_reason = f"regime {signal.regime} blocked during defensive drawdown"
                continue
            available_weight = round(max(self.config.total_exposure_cap - total_target_weight, 0.0), 4)
            if available_weight <= 0:
                signal.reject_reason = "exposure cap reached"
                continue
            target_weight = min(target_weight, available_weight)
            if target_weight <= 0:
                signal.reject_reason = "exposure cap reached"
                continue

            target_notional = round(
                min(state.equity * target_weight * self.config.notional_multiplier, self.config.max_position_notional),
                2,
            )
            if target_notional <= max(1.0, state.equity * 0.003):
                signal.reject_reason = "notional too small"
                continue

            quantity = round(target_notional / feature.latest_price, 6) if feature.latest_price else 0.0
            if quantity <= 0:
                signal.reject_reason = "quantity too small"
                continue

            stop_price = round(feature.latest_price - feature.stop_distance, 6)
            take_profit_1_price = round(feature.latest_price + (feature.stop_distance * self.config.take_profit_1_multiple), 6)
            take_profit_2_price = round(feature.latest_price + (feature.stop_distance * self.config.take_profit_2_multiple), 6)
            dynamic_trailing_atr = self.config.trailing_atr_multiple
            if feature.adx > 35.0:
                dynamic_trailing_atr *= 1.4
            elif feature.adx < 22.0:
                dynamic_trailing_atr *= 0.8
            trailing_stop_price = round(max(feature.latest_price - (feature.atr * dynamic_trailing_atr), stop_price), 6)
            rationale = list(signal.rationale)
            rationale.append(f"ADX={feature.adx:.1f} Trail={dynamic_trailing_atr:.2f}")
            rationale.append("allocated by ranked portfolio engine")
            entry_targets.append(
                PortfolioTarget(
                    symbol=signal.symbol,
                    side="buy",
                    target_weight=round(target_weight, 4),
                    target_notional=target_notional,
                    quantity=quantity,
                    regime=signal.regime,
                    signal_score=signal.score,
                    expected_edge_bps=feature.expected_edge_bps,
                    allocation_reason=f"{feature.entry_trigger} in {signal.regime} regime",
                    stop_price=stop_price,
                    take_profit_1_price=take_profit_1_price,
                    take_profit_2_price=take_profit_2_price,
                    trailing_stop_price=trailing_stop_price,
                    dynamic_trailing_atr=round(dynamic_trailing_atr, 4),
                    risk_unit=round(feature.stop_distance, 6),
                    hold_timeout_minutes=self.config.stale_position_timeout_minutes,
                    rationale=rationale,
                )
            )
            signal.accepted = True
            signal.reject_reason = None
            total_target_weight += target_weight
            total_target_notional += target_notional

        # --- Short entry allocation ---
        short_rank = 0
        for signal in [item for item in ranked_signals if item.action == "sell" and item.style == "active_short"]:
            feature = strategy_output.feature_vectors[signal.symbol]
            short_rank += 1
            if signal.score < self.config.min_signal_score:
                signal.reject_reason = f"short score {signal.score:.3f} below threshold"
                continue
            if block_new_entries:
                cooldown_only = cooldown_active and not execution_stale and not regime_stale and not kill_switch_active and not daily_loss_stop and not volatility_pause_active and not consecutive_loss_breaker and live_allowed
                if cooldown_only and signal.score >= self.config.profit_take_signal_override_score:
                    reasons.append(f"short cooldown overridden — high conviction score {signal.score:.2f}")
                else:
                    signal.reject_reason = block_reason
                    continue
            if state.positions.get(signal.symbol, 0.0) < 0:
                signal.accepted = True
                signal.reject_reason = None
                continue
            if state.positions.get(signal.symbol, 0.0) > 0:
                signal.reject_reason = "existing long position — exit first"
                continue

            target_weight = self._target_weight(signal, feature, state) * 0.6  # shorts sized even smaller
            if exiting_long_symbols and state.positions.get(signal.symbol, 0.0) == 0:
                signal.reject_reason = "long exits pending - no same-cycle flip"
                continue
            available_short = round(max(self.config.max_short_exposure - total_short_weight, 0.0), 4)
            if available_short <= 0:
                signal.reject_reason = "short exposure cap reached"
                continue
            target_weight = min(target_weight, available_short)
            target_notional = round(
                min(state.equity * target_weight * self.config.notional_multiplier, self.config.max_position_notional * 0.5),
                2,
            )
            if target_notional <= max(1.0, state.equity * 0.003):
                signal.reject_reason = "short notional too small"
                continue

            quantity = round(target_notional / feature.latest_price, 6) if feature.latest_price else 0.0
            if quantity <= 0:
                signal.reject_reason = "short quantity too small"
                continue

            stop_price = round(feature.latest_price + feature.stop_distance, 6)
            take_profit_1_price = round(feature.latest_price - (feature.stop_distance * self.config.take_profit_1_multiple), 6)
            take_profit_2_price = round(feature.latest_price - (feature.stop_distance * self.config.take_profit_2_multiple), 6)
            dynamic_trailing_atr = self.config.trailing_atr_multiple
            if feature.adx > 35.0:
                dynamic_trailing_atr *= 1.4
            elif feature.adx < 22.0:
                dynamic_trailing_atr *= 0.8
            trailing_stop_price = round(min(feature.latest_price + (feature.atr * dynamic_trailing_atr), stop_price), 6)
            rationale = list(signal.rationale)
            rationale.append(f"ADX={feature.adx:.1f} Trail={dynamic_trailing_atr:.2f}")
            rationale.append("short allocated by ranked portfolio engine")
            entry_targets.append(
                PortfolioTarget(
                    symbol=signal.symbol,
                    side="sell",
                    target_weight=round(target_weight, 4),
                    target_notional=target_notional,
                    quantity=quantity,
                    regime=signal.regime,
                    signal_score=signal.score,
                    expected_edge_bps=feature.expected_edge_bps,
                    allocation_reason=f"short_{feature.entry_trigger} in {signal.regime} regime",
                    stop_price=stop_price,
                    take_profit_1_price=take_profit_1_price,
                    take_profit_2_price=take_profit_2_price,
                    trailing_stop_price=trailing_stop_price,
                    dynamic_trailing_atr=round(dynamic_trailing_atr, 4),
                    risk_unit=round(feature.stop_distance, 6),
                    hold_timeout_minutes=self.config.stale_position_timeout_minutes,
                    rationale=rationale,
                )
            )
            signal.accepted = True
            signal.reject_reason = None
            total_short_weight += target_weight
            total_target_notional += target_notional

        for signal in ranked_signals:
            if signal.accepted:
                continue
            if signal.symbol in {target.symbol for target in exit_targets}:
                signal.accepted = True
                signal.reject_reason = None
                continue
            if signal.action != "buy" and signal.reject_reason is None:
                signal.reject_reason = "no long entry"

        targets = exit_targets + entry_targets
        approved = bool(targets)
        if not targets and not reasons:
            reasons.append("portfolio already aligned with target exposure")

        return PortfolioAssessment(
            risk_state=PortfolioRiskState(
                approved=approved,
                kill_switch_active=kill_switch_active,
                cooldown_active=cooldown_active,
                daily_loss_stop=daily_loss_stop,
                drawdown=round(drawdown, 4),
                total_target_weight=round(total_target_weight, 4),
                total_target_notional=round(total_target_notional, 2),
                live_allowed=live_allowed,
                block_new_entries=block_new_entries,
                reasons=reasons,
            ),
            targets=targets,
            ranked_signals=ranked_signals,
        )

    def _build_exit_targets(
        self,
        strategy_output: StrategyOutput,
        state: PortfolioState,
        evaluated_at: datetime,
        force_flatten: bool,
        contest_state: dict[str, object] | None = None,
    ) -> list[PortfolioTarget]:
        exit_targets: list[PortfolioTarget] = []
        for symbol, quantity in state.positions.items():
            if quantity == 0 or symbol not in strategy_output.feature_vectors:
                continue
            feature = strategy_output.feature_vectors[symbol]
            signal = strategy_output.signals[symbol]
            meta = state.position_meta.get(symbol, {})
            reasons: list[str] = []
            sell_quantity = 0.0
            buy_quantity = 0.0

            stop_price = float(meta.get("stop_price", 0.0) or 0.0)
            trailing_stop_price = float(meta.get("trailing_stop_price", 0.0) or 0.0)
            take_profit_1_price = float(meta.get("take_profit_1_price", 0.0) or 0.0)
            take_profit_2_price = float(meta.get("take_profit_2_price", 0.0) or 0.0)
            tp1_hit = bool(meta.get("tp1_hit", False))
            tp2_hit = bool(meta.get("tp2_hit", False))
            tp1_quantity = float(meta.get("tp1_quantity", quantity * 0.30) or quantity * 0.30)
            tp2_quantity = float(meta.get("tp2_quantity", quantity * 0.30) or quantity * 0.30)
            opened_at_raw = meta.get("opened_at")

            # ================================================================
            # SHORT POSITION EXIT LOGIC
            # ================================================================
            if quantity < 0:
                short_quantity = abs(quantity)
                tp1_quantity = float(meta.get("tp1_quantity", short_quantity * 0.30) or short_quantity * 0.30)
                tp2_quantity = float(meta.get("tp2_quantity", short_quantity * 0.30) or short_quantity * 0.30)
                contest_mode = bool(contest_state)
                ratchet_stage = str((contest_state or {}).get("ratchet_stage", "") or "")
                bootstrap_mode = ratchet_stage == "bootstrap"
                if force_flatten:
                    buy_quantity = short_quantity
                    reasons.append(str((contest_state or {}).get("force_flatten_reason", "") or "portfolio flatten due to risk stop"))
                else:
                    short_age_ok = True
                    if opened_at_raw:
                        try:
                            opened_at_dt = datetime.fromisoformat(opened_at_raw)
                            if opened_at_dt.tzinfo is None:
                                opened_at_dt = opened_at_dt.replace(tzinfo=UTC)
                            short_age_minutes = (evaluated_at - opened_at_dt).total_seconds() / 60
                            short_age_ok = short_age_minutes >= self.config.min_position_age_minutes
                        except ValueError:
                            pass

                    # --- Multi-tier profit waterfall (SHORT) ---
                    short_cost_basis = float(state.position_costs.get(symbol, feature.latest_price) or feature.latest_price)
                    short_unrealized_pnl = (short_cost_basis - feature.latest_price) * short_quantity
                    short_pnl_pct = (short_cost_basis - feature.latest_price) / max(short_cost_basis, 1e-9)
                    short_risk_unit = float(meta.get("risk_unit", feature.stop_distance) or feature.stop_distance)
                    short_unrealized_r = ((short_cost_basis - feature.latest_price) / max(short_risk_unit, 1e-9)) if short_risk_unit > 0 else 0.0

                    if contest_mode and short_age_ok and short_unrealized_r >= 1.0 and not tp1_hit:
                        partial_quantity = round(min(short_quantity * 0.25, short_quantity), 6)
                        if self._contest_partial_profit_ready(
                            feature=feature,
                            cost_basis=short_cost_basis,
                            quantity=partial_quantity,
                            side="short",
                        ):
                            buy_quantity = partial_quantity
                            reasons.append("contest tp1: 25% at +1.0R")
                    elif contest_mode and short_age_ok and tp1_hit and short_unrealized_r >= 2.5 and not tp2_hit:
                        partial_quantity = round(min(short_quantity * 0.35, short_quantity), 6)
                        if self._contest_partial_profit_ready(
                            feature=feature,
                            cost_basis=short_cost_basis,
                            quantity=partial_quantity,
                            side="short",
                        ):
                            buy_quantity = partial_quantity
                            reasons.append("contest tp2: 35% at +2.5R")
                    elif not contest_mode and short_age_ok and short_pnl_pct >= self.config.micro_scalp_pct:
                        short_fee_estimate = (feature.latest_price * short_quantity) * (self.config.per_trade_profit_fee_buffer_bps / 10_000)
                        short_net_pnl = short_unrealized_pnl - short_fee_estimate
                        if short_net_pnl > 0:
                            buy_quantity = short_quantity  # Full exit on micro-scalp for shorts
                            reasons.append(f"💰 short profit-take: net ${short_net_pnl:.2f} ({short_pnl_pct:.3%})")

                    if trailing_stop_price and feature.latest_price >= trailing_stop_price:
                        if signal.regime in {"trending_down"} and signal.score >= 0.60:
                            reasons.append("short trailing stop ignored due to high conviction")
                        else:
                            buy_quantity = short_quantity
                            reasons.append("short trailing stop breached")
                    if stop_price and feature.latest_price >= stop_price:
                        buy_quantity = short_quantity
                        reasons.append("short hard stop breached")
                    if signal.action == "buy" or signal.regime in {"trending_up", "breakout"}:
                        buy_quantity = short_quantity
                        reasons.append("bullish reversal against short")

                    if contest_mode and tp1_hit and short_unrealized_r >= 1.5 and feature.atr > 0:
                        trail_multiple = 1.0 if short_unrealized_r >= 4.0 else 1.2
                        tightened_trail = feature.latest_price + (feature.atr * trail_multiple)
                        if trailing_stop_price <= 0 or tightened_trail < trailing_stop_price:
                            meta["trailing_stop_price"] = round(tightened_trail, 6)
                            trailing_stop_price = meta["trailing_stop_price"]

                    # Time-decay exit for shorts
                    if opened_at_raw and short_age_ok and buy_quantity <= 0:
                        try:
                            opened_at = datetime.fromisoformat(opened_at_raw)
                            if opened_at.tzinfo is None:
                                opened_at = opened_at.replace(tzinfo=UTC)
                            age_minutes = (evaluated_at - opened_at).total_seconds() / 60
                            if contest_mode:
                                if age_minutes >= 60 and short_pnl_pct <= 0:
                                    buy_quantity = short_quantity
                                    reasons.append("contest time-decay exit: short flat/losing after 60m")
                                elif age_minutes >= 180 and short_pnl_pct > 0 and feature.trend_quality < 0.45:
                                    if not bootstrap_mode or self._contest_partial_profit_ready(
                                        feature=feature,
                                        cost_basis=short_cost_basis,
                                        quantity=short_quantity,
                                        side="short",
                                    ):
                                        buy_quantity = short_quantity
                                        reasons.append("contest time-decay exit: short winner with degraded trend")
                            else:
                                if age_minutes >= self.config.time_decay_minutes and abs(short_pnl_pct) < self.config.time_decay_min_move_pct and short_pnl_pct >= 0:
                                    buy_quantity = short_quantity
                                    reasons.append(f"time-decay exit: {age_minutes:.0f}m with only {short_pnl_pct:.4%} move")
                                if age_minutes >= self.config.stale_position_timeout_minutes and short_pnl_pct >= -0.002:
                                    buy_quantity = short_quantity
                                    reasons.append("stale short timeout")
                        except ValueError:
                            pass

                    if buy_quantity <= 0 and not contest_mode:
                        if not tp1_hit and take_profit_1_price and feature.latest_price <= take_profit_1_price:
                            buy_quantity = round(min(tp1_quantity, short_quantity), 6)
                            meta["tp1_hit"] = True
                            reasons.append(f"take profit 1 — partial exit {buy_quantity:.6f}")
                        elif tp1_hit and not tp2_hit and take_profit_2_price and feature.latest_price <= take_profit_2_price:
                            buy_quantity = round(min(tp2_quantity, short_quantity), 6)
                            meta["tp2_hit"] = True
                            reasons.append(f"take profit 2 — partial exit {buy_quantity:.6f}")

                buy_quantity = round(min(buy_quantity, short_quantity), 6)
                if buy_quantity > 0 and reasons:
                    exit_targets.append(
                        PortfolioTarget(
                            symbol=symbol,
                            side="buy",
                            target_weight=0.0,
                            target_notional=0.0,
                            quantity=buy_quantity,
                            regime=signal.regime,
                            signal_score=signal.score,
                            expected_edge_bps=feature.expected_edge_bps,
                            allocation_reason="short exit policy",
                            stop_price=stop_price,
                            take_profit_1_price=take_profit_1_price,
                            take_profit_2_price=take_profit_2_price,
                            trailing_stop_price=trailing_stop_price,
                            dynamic_trailing_atr=float(meta.get("dynamic_trailing_atr", self.config.trailing_atr_multiple) or self.config.trailing_atr_multiple),
                            risk_unit=float(meta.get("risk_unit", feature.stop_distance) or feature.stop_distance),
                            hold_timeout_minutes=self.config.stale_position_timeout_minutes,
                            rationale=list(dict.fromkeys(reasons)),
                        )
                    )
                continue

            # ================================================================
            # LONG POSITION EXIT LOGIC
            # ================================================================
            if force_flatten:
                sell_quantity = quantity
                reasons.append(str((contest_state or {}).get("force_flatten_reason", "") or "portfolio flatten due to risk stop"))
            else:
                position_age_ok = True
                position_age_minutes = 0.0
                if opened_at_raw:
                    try:
                        opened_at_dt = datetime.fromisoformat(opened_at_raw)
                        if opened_at_dt.tzinfo is None:
                            opened_at_dt = opened_at_dt.replace(tzinfo=UTC)
                        position_age_minutes = (evaluated_at - opened_at_dt).total_seconds() / 60
                        position_age_ok = position_age_minutes >= self.config.min_position_age_minutes
                    except ValueError:
                        pass

                cost_basis = float(state.position_costs.get(symbol, feature.latest_price) or feature.latest_price)
                unrealized_dollar_pnl = (feature.latest_price - cost_basis) * quantity
                pnl_pct = (feature.latest_price - cost_basis) / max(cost_basis, 1e-9)
                contest_mode = bool(contest_state)
                ratchet_stage = str((contest_state or {}).get("ratchet_stage", "") or "")
                bootstrap_mode = ratchet_stage == "bootstrap"

                # ===== MULTI-TIER PROFIT WATERFALL =====
                if not contest_mode and position_age_ok and pnl_pct >= self.config.micro_scalp_pct:
                    fee_estimate = (feature.latest_price * quantity) * (self.config.per_trade_profit_fee_buffer_bps / 10_000)
                    net_pnl = unrealized_dollar_pnl - fee_estimate
                    if net_pnl > 0:
                        if pnl_pct >= self.config.tier3_profit_pct:
                            # Tier 3: Let runner run with tight trail
                            tightened_trail = feature.latest_price * (1 - self.config.tier3_trail_pct)
                            if trailing_stop_price < tightened_trail:
                                meta["trailing_stop_price"] = round(tightened_trail, 6)
                                trailing_stop_price = tightened_trail
                                reasons.append(f"tier3 runner: trail tightened to ${tightened_trail:.2f} (+{pnl_pct:.2%})")
                        elif pnl_pct >= self.config.tier2_profit_pct and not tp1_hit:
                            # Tier 2: take 30%
                            sell_quantity = round(quantity * self.config.tier2_portion, 6)
                            meta["tp1_hit"] = True
                            reasons.append(f"💰 tier2 profit-take: {self.config.tier2_portion:.0%} @ +{pnl_pct:.3%} net ${net_pnl:.2f}")
                        else:
                            # Tier 1 Micro-scalp: take 30%
                            if not meta.get("micro_scalp_taken"):
                                sell_quantity = round(quantity * self.config.micro_scalp_portion, 6)
                                meta["micro_scalp_taken"] = True
                                reasons.append(f"💰 micro-scalp: {self.config.micro_scalp_portion:.0%} @ +{pnl_pct:.3%} net ${net_pnl:.2f}")

                # ===== Profit-Lock Ratchet =====
                risk_unit = float(meta.get("risk_unit", feature.stop_distance) or feature.stop_distance)
                unrealized_r = ((feature.latest_price - cost_basis) / max(risk_unit, 1e-9)) if risk_unit > 0 else 0.0
                if contest_mode and position_age_ok and unrealized_r >= 1.0 and not tp1_hit:
                    partial_quantity = round(quantity * 0.25, 6)
                    if self._contest_partial_profit_ready(
                        feature=feature,
                        cost_basis=cost_basis,
                        quantity=partial_quantity,
                        side="long",
                    ):
                        sell_quantity = partial_quantity
                        reasons.append("contest tp1: 25% at +1.0R")
                elif contest_mode and position_age_ok and tp1_hit and unrealized_r >= 2.5 and not tp2_hit:
                    partial_quantity = round(quantity * 0.35, 6)
                    if self._contest_partial_profit_ready(
                        feature=feature,
                        cost_basis=cost_basis,
                        quantity=partial_quantity,
                        side="long",
                    ):
                        sell_quantity = partial_quantity
                        reasons.append("contest tp2: 35% at +2.5R")
                if contest_mode and tp1_hit and unrealized_r >= 1.5 and feature.atr > 0:
                    trail_multiple = 1.0 if unrealized_r >= 4.0 else 1.2
                    tightened = feature.latest_price - (feature.atr * trail_multiple)
                    if tightened > trailing_stop_price:
                        meta["trailing_stop_price"] = round(tightened, 6)
                        trailing_stop_price = meta["trailing_stop_price"]
                # At 1.5R profit, move stop to breakeven
                if not contest_mode and unrealized_r >= self.config.breakeven_lock_r_multiple and stop_price < cost_basis:
                    meta["stop_price"] = round(cost_basis * 1.001, 6)
                    stop_price = meta["stop_price"]
                    reasons.append(f"profit-lock: stop moved to breakeven at {unrealized_r:.1f}R")
                # At 2.5R profit, lock 50% of unrealized
                if not contest_mode and unrealized_r >= self.config.profit_lock_r_multiple:
                    locked_price = cost_basis + (feature.latest_price - cost_basis) * self.config.profit_lock_pct
                    if locked_price > stop_price:
                        meta["stop_price"] = round(locked_price, 6)
                        meta["trailing_stop_price"] = round(max(float(meta.get("trailing_stop_price", 0.0) or 0.0), locked_price), 6)
                        stop_price = meta["stop_price"]
                        trailing_stop_price = meta["trailing_stop_price"]
                        reasons.append(f"profit-lock: {self.config.profit_lock_pct:.0%} locked at {unrealized_r:.1f}R")
                # Trailing stop acceleration
                if not contest_mode and unrealized_r >= 1.5 and trailing_stop_price > 0:
                    accel_factor = min(0.5, 0.12 * (unrealized_r - 1.5))
                    tightened = feature.latest_price - (feature.latest_price - trailing_stop_price) * (1.0 - accel_factor)
                    if tightened > trailing_stop_price:
                        meta["trailing_stop_price"] = round(tightened, 6)
                        trailing_stop_price = meta["trailing_stop_price"]

                # ===== Stop Loss Checks =====
                if trailing_stop_price and feature.latest_price <= trailing_stop_price:
                    if signal.regime in {"trending_up", "breakout"} and signal.score >= 0.65:
                        reasons.append("trailing stop ignored due to high conviction")
                    else:
                        sell_quantity = quantity
                        reasons.append("trailing stop breached")
                if stop_price and feature.latest_price <= stop_price:
                    sell_quantity = quantity
                    reasons.append("hard stop breached")

                # Regime breakdown — only exit if LOSING
                if signal.regime == "trending_down":
                    position_pnl = (feature.latest_price - cost_basis) * quantity
                    if position_pnl < 0:
                        sell_quantity = quantity
                        reasons.append("regime breakdown with losing position")
                    elif signal.score < 0.20:
                        sell_quantity = quantity
                        reasons.append("strong bearish regime + very weak score")

                # Negative Edge Bailout
                if feature.expected_edge_bps < 0.0 and signal.score <= (self.config.min_signal_score * 0.4):
                    sell_quantity = quantity
                    reasons.append("negative edge bailout")

                if contest_mode and opened_at_raw and position_age_ok and sell_quantity <= 0:
                    if position_age_minutes >= 60 and pnl_pct <= 0:
                        sell_quantity = quantity
                        reasons.append("contest time-decay exit: long flat/losing after 60m")
                    elif position_age_minutes >= 180 and pnl_pct > 0 and feature.trend_quality < 0.45:
                        if not bootstrap_mode or self._contest_partial_profit_ready(
                            feature=feature,
                            cost_basis=cost_basis,
                            quantity=quantity,
                            side="long",
                        ):
                            sell_quantity = quantity
                            reasons.append("contest time-decay exit: small winner with degraded trend")

                # ===== Time-decay exit (only flat/losing) =====
                if opened_at_raw and position_age_ok and sell_quantity <= 0:
                    if position_age_minutes >= self.config.time_decay_minutes and abs(pnl_pct) < self.config.time_decay_min_move_pct and pnl_pct <= 0:
                        # Position flat/losing — exit
                        sell_quantity = quantity
                        reasons.append(f"time-decay exit: {position_age_minutes:.0f}m flat/losing ({pnl_pct:.4%})")

                # Stale position timeout (only flat/losing positions)
                if opened_at_raw and sell_quantity <= 0 and not contest_mode:
                    try:
                        opened_at = datetime.fromisoformat(opened_at_raw)
                        if opened_at.tzinfo is None:
                            opened_at = opened_at.replace(tzinfo=UTC)
                        age_minutes = (evaluated_at - opened_at).total_seconds() / 60
                        if age_minutes >= self.config.stale_position_timeout_minutes and pnl_pct <= 0.002:
                            sell_quantity = quantity
                            reasons.append("stale position timeout (flat/losing)")
                    except ValueError:
                        pass

                # Traditional TP levels (if waterfall hasn't triggered)
                if sell_quantity <= 0 and not contest_mode:
                    if not tp1_hit and take_profit_1_price and feature.latest_price >= take_profit_1_price:
                        sell_quantity = round(min(tp1_quantity, quantity), 6)
                        meta["tp1_hit"] = True
                        reasons.append(f"take profit 1 — partial exit {sell_quantity:.6f}")
                    elif tp1_hit and not tp2_hit and take_profit_2_price and feature.latest_price >= take_profit_2_price:
                        sell_quantity = round(min(tp2_quantity, quantity), 6)
                        meta["tp2_hit"] = True
                        reasons.append(f"take profit 2 — partial exit {sell_quantity:.6f}")

            sell_quantity = round(min(sell_quantity, quantity), 6)
            if sell_quantity <= 0 or not reasons:
                continue

            exit_targets.append(
                PortfolioTarget(
                    symbol=symbol,
                    side="sell",
                    target_weight=0.0,
                    target_notional=0.0,
                    quantity=sell_quantity,
                    regime=signal.regime,
                    signal_score=signal.score,
                    expected_edge_bps=feature.expected_edge_bps,
                    allocation_reason="exit policy",
                    stop_price=stop_price,
                    take_profit_1_price=take_profit_1_price,
                    take_profit_2_price=take_profit_2_price,
                    trailing_stop_price=trailing_stop_price,
                    dynamic_trailing_atr=float(meta.get("dynamic_trailing_atr", self.config.trailing_atr_multiple) or self.config.trailing_atr_multiple),
                    risk_unit=float(meta.get("risk_unit", feature.stop_distance) or feature.stop_distance),
                    hold_timeout_minutes=self.config.stale_position_timeout_minutes,
                    rationale=list(dict.fromkeys(reasons)),
                )
            )
        return exit_targets

    def _is_contest_profile(self) -> bool:
        return self.config.profile == "mt5_contest"

    @staticmethod
    def _utc_time(value: str | None) -> dt_time | None:
        if not value:
            return None
        try:
            hour, minute = value.split(":", 1)
            return dt_time(hour=int(hour), minute=int(minute))
        except (TypeError, ValueError):
            return None

    def _contest_force_flatten_reason(self, evaluated_at: datetime) -> tuple[bool, str | None]:
        if not self.config.contest_intraday_only:
            return False, None
        cutoff = self._utc_time(self.config.contest_force_flat_time_utc)
        friday_cutoff = self._utc_time(self.config.contest_friday_force_flat_time_utc)
        weekday = evaluated_at.weekday()
        if weekday >= 5:
            return True, "contest intraday flatten: weekend carry not allowed"
        if weekday == 4 and friday_cutoff and evaluated_at.time() >= friday_cutoff:
            return True, "contest intraday flatten: Friday cutoff reached"
        if cutoff and evaluated_at.time() >= cutoff:
            return True, "contest intraday flatten: daily cutoff reached"
        return False, None

    def _contest_session_window_open(self, symbol: str, evaluated_at: datetime) -> bool:
        weekday = evaluated_at.weekday()
        if symbol in {"BTCUSD", "ETHUSD"}:
            return True
        if weekday >= 5:
            return False
        current = evaluated_at.time()
        fx_and_metals = {"EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD", "XAUUSD", "XAGUSD"}
        indices_and_energy = {"XTIUSD", "XBRUSD", "US500", "NAS100", "US30", "GER40", "UK100"}
        if symbol in fx_and_metals:
            return dt_time(5, 0) <= current <= dt_time(20, 30)
        if symbol in indices_and_energy:
            return dt_time(12, 30) <= current <= dt_time(20, 30)
        return dt_time(5, 0) <= current <= dt_time(20, 30)

    def _contest_equity_band(self, state: PortfolioState) -> ContestEquityBand | None:
        if not self.config.contest_equity_bands:
            return None
        realized_equity = (state.starting_equity or state.equity) + state.realized_pnl
        selected = self.config.contest_equity_bands[0]
        for band in self.config.contest_equity_bands:
            if realized_equity >= band.equity_floor:
                selected = band
        return selected

    @staticmethod
    def _contest_metrics(state: PortfolioState) -> dict[str, object]:
        contest_state = state.contest_state if isinstance(state.contest_state, dict) else {}
        closed_pnl_total = round(float(contest_state.get("closed_pnl_total", state.realized_pnl) or state.realized_pnl or 0.0), 2)
        profitable_closes = int(contest_state.get("profitable_closes", 0) or 0)
        loss_closes = int(contest_state.get("loss_closes", 0) or 0)
        last_closed_profit = round(float(contest_state.get("last_closed_profit", 0.0) or 0.0), 2)
        consecutive_closed_losses = int(contest_state.get("consecutive_closed_losses", 0) or 0)
        milestone_reached = profitable_closes >= 2 and closed_pnl_total >= 500.0
        broker_ledger_divergence = bool(contest_state.get("broker_ledger_divergence", False))
        return {
            "closed_pnl_total": closed_pnl_total,
            "profitable_closes": profitable_closes,
            "loss_closes": loss_closes,
            "last_closed_profit": last_closed_profit,
            "consecutive_closed_losses": consecutive_closed_losses,
            "milestone_reached": milestone_reached,
            "broker_ledger_divergence": broker_ledger_divergence,
        }

    def _contest_realized_balance(self, state: PortfolioState, closed_pnl_total: float | None = None) -> float:
        baseline = state.starting_equity or state.equity
        realized = state.realized_pnl if closed_pnl_total is None else closed_pnl_total
        return round(max(baseline + realized, 0.0), 2)

    def _contest_partial_profit_threshold(
        self,
        *,
        feature: FeatureVector,
        quantity: float,
    ) -> float:
        if quantity <= 0 or feature.latest_price <= 0:
            return float(self.config.per_trade_profit_min_usd)
        fee_and_spread_bps = max(float(feature.spread_bps or 0.0), 0.0) + float(self.config.per_trade_profit_fee_buffer_bps)
        fee_and_spread_cost = feature.latest_price * quantity * (fee_and_spread_bps / 10_000)
        return round(max(float(self.config.per_trade_profit_min_usd), fee_and_spread_cost), 2)

    def _contest_partial_profit_ready(
        self,
        *,
        feature: FeatureVector,
        cost_basis: float,
        quantity: float,
        side: str,
    ) -> bool:
        if quantity <= 0:
            return False
        if side == "long":
            gross_pnl = max((feature.latest_price - cost_basis) * quantity, 0.0)
        else:
            gross_pnl = max((cost_basis - feature.latest_price) * quantity, 0.0)
        return round(gross_pnl, 2) >= self._contest_partial_profit_threshold(feature=feature, quantity=quantity)

    def describe_contest_state(
        self,
        state: PortfolioState,
        evaluated_at: datetime,
        drawdown: float | None = None,
    ) -> dict[str, object]:
        if not self._is_contest_profile():
            return {}

        baseline = state.starting_equity or state.equity
        metrics = self._contest_metrics(state)
        closed_pnl_total = float(metrics["closed_pnl_total"])
        realized_balance = self._contest_realized_balance(state, closed_pnl_total)
        profitable_closes = int(metrics["profitable_closes"])
        loss_closes = int(metrics["loss_closes"])
        last_closed_profit = float(metrics["last_closed_profit"])
        consecutive_closed_losses = int(metrics["consecutive_closed_losses"])
        milestone_reached = bool(metrics["milestone_reached"])
        broker_ledger_divergence = bool(metrics["broker_ledger_divergence"])

        drawdown = drawdown if drawdown is not None else max(
            0.0,
            ((state.peak_equity or state.equity or baseline) - state.equity) / max((state.peak_equity or state.equity or baseline), 1e-9),
        )
        manage_only = False
        ratchet_stage = "bootstrap"
        band_label = "bootstrap"
        band_equity_floor = round(baseline, 2)
        next_band_equity = round(baseline + 500.0, 2)
        next_closed_pnl_target = 500.0
        configured_risk_pct = 0.015
        configured_notional_cap_multiple = 3.0
        max_new_positions = 1
        band: ContestEquityBand | None = None

        realized_balance_loss_limit = max(realized_balance, baseline)
        if consecutive_closed_losses >= 2 or closed_pnl_total <= -(realized_balance_loss_limit * 0.02):
            manage_only = True
            ratchet_stage = "manage_only"
            band_label = "manage-only"
            configured_risk_pct = 0.0
            configured_notional_cap_multiple = 0.0
            max_new_positions = 0
            next_closed_pnl_target = 0.0
            next_band_equity = realized_balance
        elif milestone_reached and closed_pnl_total < 2_500.0:
            ratchet_stage = "acceleration"
            band_label = "acceleration"
            configured_risk_pct = 0.03
            configured_notional_cap_multiple = 6.0
            max_new_positions = 2
            next_closed_pnl_target = 2_500.0
            next_band_equity = round(baseline + 2_500.0, 2)
        elif milestone_reached:
            ratchet_stage = "banded"
            band = self._contest_equity_band(state)
            if band is not None:
                band_label = band.label or f"{int(band.equity_floor):,}+"
                band_equity_floor = band.equity_floor
                configured_risk_pct = float(band.risk_pct)
                configured_notional_cap_multiple = float(band.notional_cap_multiple)
            max_new_positions = self.config.contest_active_symbol_cap or self.config.max_positions
            next_closed_pnl_target = 0.0
            next_band_equity = None
            for candidate in self.config.contest_equity_bands:
                if candidate.equity_floor > realized_balance:
                    next_band_equity = candidate.equity_floor
                    break

        new_entry_risk_scalar = 1.0
        block_new_entries = False
        force_flatten = False
        top_rank_only = False
        throttle_reasons: list[str] = []

        if manage_only:
            block_new_entries = True
            throttle_reasons.append("contest manage-only: bootstrap loss guard triggered")

        for throttle in self.config.contest_drawdown_reduce_bands:
            if drawdown >= throttle.threshold_pct:
                new_entry_risk_scalar = throttle.risk_scalar
                if throttle.max_new_positions is not None:
                    max_new_positions = throttle.max_new_positions
                block_new_entries = block_new_entries or throttle.block_new_entries
                force_flatten = force_flatten or throttle.force_flatten
                if throttle.reason:
                    throttle_reasons.append(throttle.reason)

        realized_pnl_pct = (closed_pnl_total / baseline) if baseline else 0.0
        if ratchet_stage == "banded":
            for profit_lock in self.config.contest_profit_lock_bands:
                if realized_pnl_pct >= profit_lock.realized_pnl_pct:
                    new_entry_risk_scalar *= profit_lock.risk_scalar
                    top_rank_only = top_rank_only or profit_lock.top_rank_only
                    if profit_lock.reason:
                        throttle_reasons.append(profit_lock.reason)

        force_flat_by_time, force_flat_reason = self._contest_force_flatten_reason(evaluated_at)
        if force_flat_by_time:
            force_flatten = True
            block_new_entries = True
            if force_flat_reason:
                throttle_reasons.append(force_flat_reason)

        cutoff = self._utc_time(
            self.config.contest_friday_force_flat_time_utc if evaluated_at.weekday() == 4 else self.config.contest_force_flat_time_utc
        )
        force_flat_at = None
        if cutoff is not None:
            force_flat_at = datetime.combine(evaluated_at.date(), cutoff, tzinfo=UTC).isoformat()

        effective_risk_pct = round(configured_risk_pct * new_entry_risk_scalar, 4)
        if manage_only:
            milestone_status = "manage_only"
        else:
            milestone_status = "reached" if milestone_reached else "pending"

        return {
            "contest_band": band_label,
            "contest_band_equity_floor": band_equity_floor,
            "next_band_equity": next_band_equity,
            "next_closed_pnl_target": next_closed_pnl_target,
            "band_risk_pct": round(configured_risk_pct, 4),
            "band_notional_cap_multiple": round(configured_notional_cap_multiple, 2),
            "new_entry_risk_scalar": round(new_entry_risk_scalar, 4),
            "effective_risk_pct": effective_risk_pct,
            "session_starting_equity": round(baseline, 2),
            "session_peak_equity": round(state.peak_equity or state.equity, 2),
            "realized_balance": realized_balance,
            "peak_to_current_drawdown": round(drawdown, 4),
            "realized_pnl": round(closed_pnl_total, 2),
            "closed_pnl_total": round(closed_pnl_total, 2),
            "unrealized_pnl": round(state.total_pnl - closed_pnl_total, 2),
            "profitable_closes": profitable_closes,
            "loss_closes": loss_closes,
            "last_closed_profit": round(last_closed_profit, 2),
            "consecutive_closed_losses": consecutive_closed_losses,
            "milestone_reached": milestone_reached,
            "milestone_status": milestone_status,
            "ratchet_stage": ratchet_stage,
            "manage_only": manage_only,
            "broker_ledger_divergence": broker_ledger_divergence,
            "max_new_positions": max_new_positions,
            "block_new_entries": block_new_entries,
            "top_rank_only": top_rank_only,
            "force_flatten": force_flatten,
            "force_flat_reason": force_flat_reason,
            "force_flatten_reason": force_flat_reason,
            "force_flat_at": force_flat_at,
            "throttle_reasons": list(dict.fromkeys(throttle_reasons)),
            "_band": band,
        }

    def _build_contest_target(
        self,
        *,
        signal: RankedSignal,
        feature: FeatureVector,
        state: PortfolioState,
        side: str,
        contest_state: dict[str, object],
    ) -> PortfolioTarget | None:
        price = feature.latest_price
        risk_unit = float(feature.stop_distance or max(price * self.config.min_stop_pct, 0.0))
        if price <= 0 or risk_unit <= 0:
            return None
        realized_balance = max(float(contest_state.get("realized_balance", self._contest_realized_balance(state)) or self._contest_realized_balance(state)), 0.0)
        effective_risk_pct = float(contest_state.get("effective_risk_pct", 0.0) or 0.0)
        if effective_risk_pct <= 0 or realized_balance <= 0:
            return None
        risk_dollars = max(realized_balance * effective_risk_pct, 0.0)
        raw_quantity = risk_dollars / risk_unit if risk_unit > 0 else 0.0
        notional_cap_multiple = float(contest_state.get("band_notional_cap_multiple", 0.0) or 0.0)
        notional_cap = min(realized_balance * notional_cap_multiple, self.config.max_position_notional)
        target_notional = min(raw_quantity * price, notional_cap)
        quantity = round(target_notional / price, 6) if price > 0 else 0.0
        if quantity <= 0:
            return None
        risk_amount = round(quantity * risk_unit, 2)
        target_weight = round(target_notional / max(state.equity, 1e-9), 4) if state.equity > 0 else 0.0
        if side == "buy":
            stop_price = round(price - risk_unit, 6)
            take_profit_1_price = round(price + risk_unit, 6)
            take_profit_2_price = round(price + (risk_unit * 2.5), 6)
        else:
            stop_price = round(price + risk_unit, 6)
            take_profit_1_price = round(price - risk_unit, 6)
            take_profit_2_price = round(price - (risk_unit * 2.5), 6)
        rationale = list(signal.rationale)
        rationale.append(f"contest band {contest_state.get('contest_band')}")
        rationale.append(f"risk ${risk_amount:.2f} cap ${notional_cap:.2f}")
        return PortfolioTarget(
            symbol=signal.symbol,
            side=side,
            target_weight=target_weight,
            target_notional=round(target_notional, 2),
            quantity=quantity,
            regime=signal.regime,
            signal_score=signal.score,
            expected_edge_bps=feature.expected_edge_bps,
            allocation_reason=f"{feature.entry_trigger} in {signal.regime} regime",
            stop_price=stop_price,
            take_profit_1_price=take_profit_1_price,
            take_profit_2_price=take_profit_2_price,
            trailing_stop_price=stop_price,
            dynamic_trailing_atr=1.2,
            risk_unit=round(risk_unit, 6),
            risk_amount=risk_amount,
            contest_band=str(contest_state.get("contest_band", "")),
            contest_risk_pct=float(contest_state.get("effective_risk_pct", 0.0) or 0.0),
            notional_cap=round(notional_cap, 2),
            hold_timeout_minutes=self.config.stale_position_timeout_minutes,
            rationale=rationale,
        )

    def _build_contest_entry_targets(
        self,
        *,
        strategy_output: StrategyOutput,
        state: PortfolioState,
        ranked_signals: list[RankedSignal],
        exit_targets: list[PortfolioTarget],
        block_new_entries: bool,
        block_reason: str,
        contest_state: dict[str, object],
        evaluated_at: datetime,
    ) -> tuple[list[PortfolioTarget], float, float]:
        entry_targets: list[PortfolioTarget] = []
        candidates: list[tuple[RankedSignal, PortfolioTarget]] = []
        open_symbols = {symbol for symbol, quantity in state.positions.items() if quantity != 0}
        full_exit_symbols = {
            target.symbol
            for target in exit_targets
            if abs(target.quantity) >= abs(state.positions.get(target.symbol, 0.0))
        }
        retained_open_symbols = open_symbols - full_exit_symbols
        available_slots = max(
            int(contest_state.get("max_new_positions", self.config.contest_active_symbol_cap or self.config.max_positions))
            - len(retained_open_symbols),
            0,
        )
        if bool(contest_state.get("top_rank_only", False)):
            available_slots = min(available_slots, 1)
        if block_new_entries or bool(contest_state.get("block_new_entries", False)):
            available_slots = 0

        exiting_long_symbols = {
            target.symbol for target in exit_targets if target.side == "sell" and state.positions.get(target.symbol, 0.0) > 0
        }
        exiting_short_symbols = {
            target.symbol for target in exit_targets if target.side == "buy" and state.positions.get(target.symbol, 0.0) < 0
        }

        for signal in ranked_signals:
            side: str | None = None
            if signal.action == "buy":
                side = "buy"
            elif signal.action == "sell" and signal.style == "active_short":
                side = "sell"
            else:
                if signal.reject_reason is None and signal.action != "hold":
                    signal.reject_reason = "no contest entry"
                continue

            feature = strategy_output.feature_vectors[signal.symbol]
            if signal.score < self.config.min_signal_score:
                signal.reject_reason = f"score {signal.score:.3f} below {self.config.min_signal_score}"
                continue
            if feature.spread_bps > self.config.max_spread_bps:
                signal.reject_reason = "spread too wide"
                continue
            if feature.expected_edge_bps < self.config.min_expected_edge_bps:
                signal.reject_reason = "expected edge below floor"
                continue
            if block_new_entries or bool(contest_state.get("block_new_entries", False)):
                signal.reject_reason = block_reason
                continue
            if state.positions.get(signal.symbol, 0.0) > 0 and side == "buy":
                signal.accepted = True
                signal.reject_reason = None
                continue
            if state.positions.get(signal.symbol, 0.0) < 0 and side == "sell":
                signal.accepted = True
                signal.reject_reason = None
                continue
            if not self._contest_session_window_open(signal.symbol, evaluated_at):
                signal.reject_reason = "outside contest session window"
                continue
            if side == "buy" and exiting_short_symbols and state.positions.get(signal.symbol, 0.0) == 0:
                signal.reject_reason = "short exits pending - no same-cycle flip"
                continue
            if side == "sell" and exiting_long_symbols and state.positions.get(signal.symbol, 0.0) == 0:
                signal.reject_reason = "long exits pending - no same-cycle flip"
                continue
            if side == "buy" and state.positions.get(signal.symbol, 0.0) < 0:
                signal.reject_reason = "existing short position — exit first"
                continue
            if side == "sell" and state.positions.get(signal.symbol, 0.0) > 0:
                signal.reject_reason = "existing long position — exit first"
                continue
            target = self._build_contest_target(
                signal=signal,
                feature=feature,
                state=state,
                side=side,
                contest_state=contest_state,
            )
            if target is None:
                signal.reject_reason = "quantity too small"
                continue
            candidates.append((signal, target))

        candidates.sort(key=lambda item: item[0].score, reverse=True)
        selected = candidates[:available_slots]
        selected_symbols = {target.symbol for _, target in selected}
        for signal, target in selected:
            signal.accepted = True
            signal.reject_reason = None
            entry_targets.append(target)
        for signal, _ in candidates[available_slots:]:
            if signal.symbol not in selected_symbols:
                signal.reject_reason = "outside contest shortlist"

        total_target_weight = round(sum(target.target_weight for target in entry_targets), 4)
        total_target_notional = round(sum(target.target_notional for target in entry_targets), 2)
        return entry_targets, total_target_weight, total_target_notional

    def _target_weight(self, signal: RankedSignal, feature: FeatureVector, state: PortfolioState) -> float:
        base_weight = min(max(signal.score * 0.30, 0.08), self.config.max_symbol_weight)
        volatility_scalar = max(0.55, 1.0 - min(feature.atr_pct / max(0.05, 1e-9), 0.45))
        liquidity_scalar = min(1.15, max(0.70, feature.liquidity_score + 0.15))
        risk_scalar = min(1.10, max(0.70, feature.risk_efficiency + 0.20))

        # Regime-Adaptive Position Sizing
        regime_scalar = 1.0
        if signal.regime in {"trending_up", "breakout"}:
            regime_scalar = 1.25
        elif signal.regime in {"mean_reversion"}:
            regime_scalar = 1.0
        elif signal.regime in {"mean_reverting_choppy"}:
            regime_scalar = 0.25  # treat same as choppy
        elif signal.regime == "choppy":
            regime_scalar = 0.25
        elif signal.regime == "trending_down":
            regime_scalar = 0.70

        # Correlation penalty
        total_correlated_exposure = 0.0
        if state and state.equity > 0:
            for current_symbol, qty in state.positions.items():
                if qty != 0:
                    val = abs(qty * state.position_costs.get(current_symbol, 0.0))
                    total_correlated_exposure += (val / state.equity)
        macro_saturation = min(total_correlated_exposure / max(self.config.total_exposure_cap, 0.01), 1.0)
        correlation_penalty = max(
            0.40,
            1.0
            - (max(abs(feature.correlation_to_benchmark) - self.config.correlation_penalty_start, 0.0)
               / max(1.0 - self.config.correlation_penalty_start, 1e-9)
               * 0.50 * macro_saturation),
        )

        payoff_ratio = max(feature.risk_efficiency * 2.0, 1.0)
        win_probability = min(max(0.45 + (signal.score - 0.5) * 1.0, 0.25), 0.80)
        kelly_fraction = max(((payoff_ratio * win_probability) - (1 - win_probability)) / payoff_ratio, 0.05)
        kelly_scalar = min(max(kelly_fraction * 2.0, 0.60), 1.25)

        performance_scalar = 1.0
        if signal.style == "active_short":
            performance_scalar *= 0.75
        elif signal.style in {"vwap_bounce", "mean_reversion"}:
            performance_scalar *= 1.10  # Boost highest-probability patterns

        weight = base_weight * volatility_scalar * liquidity_scalar * risk_scalar * correlation_penalty * kelly_scalar * performance_scalar * regime_scalar
        if signal.symbol in {"BTCUSD", "ETHUSD"}:
            weight = min(weight, self.config.max_major_weight)
        return round(min(weight, self.config.max_symbol_weight), 4)

    @staticmethod
    def _clone_ranked_signal(signal: RankedSignal) -> RankedSignal:
        return RankedSignal(
            symbol=signal.symbol,
            action=signal.action,
            style=signal.style,
            regime=signal.regime,
            score=signal.score,
            target_bias=signal.target_bias,
            rank=signal.rank,
            accepted=signal.accepted,
            reject_reason=signal.reject_reason,
            rationale=list(signal.rationale),
        )
