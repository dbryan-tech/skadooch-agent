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
class StrategyOutput:
    feature_vectors: dict[str, FeatureVector]
    regimes: dict[str, RegimeState]
    signals: dict[str, AlphaSignal]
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
    reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class PortfolioAssessment:
    risk_state: PortfolioRiskState
    targets: list[PortfolioTarget] = field(default_factory=list)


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
    raw: dict[str, Any] = field(default_factory=dict)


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
    targets: list[PortfolioTarget] = field(default_factory=list)
    executions: list[ExecutionResult] = field(default_factory=list)
    validation_bundles: list[ValidationBundle] = field(default_factory=list)


@dataclass(slots=True)
class DailyReport:
    date: str
    mode: str
    total_realized_pnl: float
    total_unrealized_pnl: float
    trade_count: int
    max_drawdown: float
    validation_score: float
    report_path: str
    chart_path: str
    social_post: str
    artifacts: list[str] = field(default_factory=list)
    symbol_attribution: dict[str, dict[str, float | int]] = field(default_factory=dict)
    portfolio_risk: dict[str, Any] = field(default_factory=dict)
    active_regimes: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class BacktestResult:
    initial_cash: float
    final_equity: float
    trade_count: int
    max_drawdown: float
    equity_curve: list[float]
    signals_generated: int
    symbol_attribution: dict[str, dict[str, float | int]] = field(default_factory=dict)
    risk_summary: dict[str, int | float] = field(default_factory=dict)
