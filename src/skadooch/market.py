from __future__ import annotations

from collections.abc import Mapping

from skadooch.schemas.models import MarketSnapshot, SymbolMarketWindow


MarketInput = dict[str, list[MarketSnapshot]] | dict[str, SymbolMarketWindow]


def normalize_market_input(
    snapshots: MarketInput | list[MarketSnapshot] | dict[str, dict[str, list[MarketSnapshot]]],
) -> dict[str, SymbolMarketWindow]:
    if isinstance(snapshots, list):
        if not snapshots:
            raise ValueError("market input cannot be empty")
        return {snapshots[-1].symbol: SymbolMarketWindow(regime=list(snapshots), execution=list(snapshots))}

    normalized: dict[str, SymbolMarketWindow] = {}
    for symbol, value in snapshots.items():
        if isinstance(value, SymbolMarketWindow):
            normalized[symbol] = SymbolMarketWindow(
                regime=list(value.regime),
                execution=list(value.execution),
                order_book_imbalance=value.order_book_imbalance,
            )
            continue
        if isinstance(value, Mapping):
            regime = list(value.get("regime", []))
            execution = list(value.get("execution", []))
            normalized[symbol] = SymbolMarketWindow(
                regime=regime if regime else list(execution),
                execution=execution if execution else list(regime),
                order_book_imbalance=float(value.get("order_book_imbalance", 0.0) or 0.0),
            )
            continue
        normalized[symbol] = SymbolMarketWindow(regime=list(value), execution=list(value))

    if not normalized:
        raise ValueError("market input cannot be empty")
    return normalized


def latest_execution_snapshot(market: dict[str, SymbolMarketWindow], symbol: str) -> MarketSnapshot:
    return market[symbol].execution[-1]


def latest_regime_snapshot(market: dict[str, SymbolMarketWindow], symbol: str) -> MarketSnapshot:
    return market[symbol].regime[-1]
