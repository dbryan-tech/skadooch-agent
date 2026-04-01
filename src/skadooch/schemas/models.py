from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


def _convert(value: Any) -> Any:
    if is_dataclass(value):
        return {key: _convert(inner) for key, inner in asdict(value).items()}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, list):
        return [_convert(item) for item in value]
    if isinstance(value, dict):
        return {key: _convert(inner) for key, inner in value.items()}
    return value


def to_dict(value: Any) -> dict[str, Any]:
    return _convert(value)


@dataclass(slots=True)
class MarketSnapshot:
    symbol: str
    timestamp: datetime
    price: float
    volume: float
    bid: float
    ask: float
    source: str
    interval_minutes: int = 60
    open: float = 0.0
    high: float = 0.0
    low: float = 0.0


@dataclass(slots=True)
class SymbolMarketWindow:
    regime: list[MarketSnapshot] = field(default_factory=list)
    execution: list[MarketSnapshot] = field(default_factory=list)
    order_book_imbalance: float = 0.0


@dataclass(slots=True)
class FeatureVector:
    symbol: str
    timestamp: datetime
    latest_price: float
    fast_ma: float
    slow_ma: float
    momentum_1h: float
    momentum_4h: float
    volatility: float
    pullback: float
    relative_strength: float
    correlation_to_benchmark: float
    # --- New indicator fields ---
    rsi: float = 50.0
    bb_upper: float = 0.0
    bb_lower: float = 0.0
    bb_middle: float = 0.0
    bb_width: float = 0.0
    bb_squeeze_active: bool = False
    macd_line: float = 0.0
    macd_signal: float = 0.0
    macd_histogram: float = 0.0
    atr: float = 0.0
    atr_pct: float = 0.0
    vwap: float = 0.0
    volume_surge: bool = False
    volume_surge_ratio: float = 1.0
    order_book_imbalance: float = 0.0
    adx: float = 0.0
    stoch_rsi: float = 50.0
    regime_interval_minutes: int = 60
    execution_interval_minutes: int = 5
    regime_freshness_sec: float = 0.0
    execution_freshness_sec: float = 0.0
    spread_bps: float = 0.0
    expected_edge_bps: float = 0.0
    trend_quality: float = 0.0
    liquidity_score: float = 0.0
    risk_efficiency: float = 0.0
    breakout_level: float = 0.0
    stop_distance: float = 0.0
    stop_distance_pct: float = 0.0
    obv_trend: float = 0.0
    ichimoku_baseline: float = 0.0
    ichimoku_conversion: float = 0.0
    ichimoku_cloud: float = 0.0
    heikin_ashi_bias: float = 0.0
    atr_spike_ratio: float = 1.0
    fear_greed_value: float = 50.0
    fear_greed_trend: str = "neutral"
    sentiment_score: float = 0.0
    confluence_score: float = 0.0
    session_bias: float = 1.0
    entry_trigger: str = "none"


@dataclass(slots=True)
class RegimeState:
    symbol: str
    regime: str
    trend_score: float
    volatility_score: float
    confidence: float
    rationale: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SignalDecision:
    symbol: str
    action: str
    confidence: float
    regime: str
    rationale: list[str] = field(default_factory=list)
    target_notional: float = 0.0


@dataclass(slots=True)
class AlphaSignal:
    symbol: str
    action: str
    style: str
    score: float
    regime: str
    target_bias: float
    rationale: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RankedSignal:
    symbol: str
    action: str
    style: str
    regime: str
    score: float
    target_bias: float
    rank: int
    accepted: bool = False
    reject_reason: str | None = None
    rationale: list[str] = field(default_factory=list)


@dataclass(slots=True)
class StrategyOutput:
    feature_vectors: dict[str, FeatureVector]
    regimes: dict[str, RegimeState]
    signals: dict[str, AlphaSignal]
    ranked_signals: list[RankedSignal]
    benchmark_symbol: str


@dataclass(slots=True)
class PortfolioTarget:
    symbol: str
    side: str
    target_weight: float
    target_notional: float
    quantity: float
    regime: str
    signal_score: float
    expected_edge_bps: float = 0.0
    allocation_reason: str = ""
    stop_price: float = 0.0
    take_profit_1_price: float = 0.0
    take_profit_2_price: float = 0.0
    trailing_stop_price: float = 0.0
    dynamic_trailing_atr: float = 0.0
    risk_unit: float = 0.0
    risk_amount: float = 0.0
    contest_band: str = ""
    contest_risk_pct: float = 0.0
    notional_cap: float = 0.0
    hold_timeout_minutes: int = 0
    rationale: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RiskDecision:
    approved: bool
    side: str
    quantity: float
    max_notional: float
    stop_loss_pct: float
    take_profit_pct: float
    reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class PortfolioRiskState:
    approved: bool
    kill_switch_active: bool
    cooldown_active: bool
    daily_loss_stop: bool
    drawdown: float
    total_target_weight: float
    total_target_notional: float
    live_allowed: bool
    block_new_entries: bool = False
    reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class PortfolioAssessment:
    risk_state: PortfolioRiskState
    targets: list[PortfolioTarget] = field(default_factory=list)
    ranked_signals: list[RankedSignal] = field(default_factory=list)


@dataclass(slots=True)
class TradeIntent:
    intent_id: str
    symbol: str
    side: str
    quantity: float
    limit_price: float
    chain_id: int
    risk_router_address: str
    wallet_address: str
    created_at: datetime
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ExecutionResult:
    execution_id: str
    mode: str
    accepted: bool
    symbol: str
    side: str
    quantity: float
    fill_price: float
    notional: float
    timestamp: datetime
    reference: str
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    fee_paid: float = 0.0
    slippage_paid: float = 0.0
    applied_slippage_bps: float = 0.0
    expected_edge_bps: float = 0.0
    hold_duration_minutes: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class PositionSnapshot:
    symbol: str
    quantity: float
    cost_basis: float
    mark_price: float
    market_value: float
    unrealized_pnl: float
    exposure_pct: float
    opened_at: str | None = None
    age_minutes: float = 0.0
    stop_price: float = 0.0
    trailing_stop_price: float = 0.0
    take_profit_price: float = 0.0
    take_profit_1_price: float = 0.0
    take_profit_2_price: float = 0.0
    expected_edge_bps: float = 0.0
    risk_unit: float = 0.0
    stop_risk_usd: float = 0.0
    position_notional: float = 0.0
    contest_band: str = ""
    regime: str = "unknown"
    entry_trigger: str = "none"
    allocation_reason: str = ""


@dataclass(slots=True)
class RuntimeStatus:
    runtime_health: str
    last_cycle_at: str | None = None
    last_success_at: str | None = None
    last_cycle_duration_ms: int = 0
    data_freshness_sec: float = 0.0
    regime_freshness_sec: float = 0.0
    execution_freshness_sec: float = 0.0
    cycle_count: int = 0
    heartbeat_at: str | None = None


@dataclass(slots=True)
class ValidationBundle:
    bundle_id: str
    symbol: str
    feature_vector: FeatureVector
    regime_state: RegimeState
    alpha_signal: AlphaSignal
    portfolio_target: PortfolioTarget
    risk_state: PortfolioRiskState
    created_at: datetime


@dataclass(slots=True)
class ValidationArtifact:
    artifact_id: str
    artifact_type: str
    intent_id: str
    path: str
    created_at: datetime
    payload: dict[str, Any]


@dataclass(slots=True)
class CycleResult:
    cycle_id: str
    mode: str
    timestamp: datetime
    risk_state: PortfolioRiskState
    regimes: dict[str, str]
    starting_equity: float = 0.0
    targets: list[PortfolioTarget] = field(default_factory=list)
    executions: list[ExecutionResult] = field(default_factory=list)
    validation_bundles: list[ValidationBundle] = field(default_factory=list)
    ranked_signals: list[RankedSignal] = field(default_factory=list)
    open_positions: list[PositionSnapshot] = field(default_factory=list)
    runtime: RuntimeStatus | None = None
    equity: float = 0.0
    total_pnl: float = 0.0
    goal: dict[str, Any] = field(default_factory=dict)
    contest_state: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DailyReport:
    date: str
    mode: str
    report_kind: str
    total_realized_pnl: float
    total_unrealized_pnl: float
    expectancy: float
    win_rate: float
    profit_factor: float | str
    exposure_pct: float
    fees_paid: float
    slippage_paid: float
    trade_count: int
    max_drawdown: float
    validation_score: float
    report_path: str
    chart_path: str
    social_post: str
    goal_progress: dict[str, Any] = field(default_factory=dict)
    social_posts: dict[str, str] = field(default_factory=dict)
    artifacts: list[str] = field(default_factory=list)
    symbol_attribution: dict[str, dict[str, float | int]] = field(default_factory=dict)
    portfolio_risk: dict[str, Any] = field(default_factory=dict)
    active_regimes: dict[str, str] = field(default_factory=dict)
    sharpe_ratio: float = 0.0
    sortino_ratio: float = 0.0
    calmar_ratio: float = 0.0
    social_engagement_score: float = 0.0


@dataclass(slots=True)
class BacktestResult:
    initial_cash: float
    final_equity: float
    trade_count: int
    max_drawdown: float
    equity_curve: list[float]
    fees_paid: float
    slippage_paid: float
    signals_generated: int
    symbol_attribution: dict[str, dict[str, float | int]] = field(default_factory=dict)
    risk_summary: dict[str, int | float] = field(default_factory=dict)
