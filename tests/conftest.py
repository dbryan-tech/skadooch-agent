from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture
def sample_snapshots():
    from skadooch.schemas.models import MarketSnapshot

    start = datetime(2026, 3, 29, 9, 0, tzinfo=UTC)
    prices = [100.0 + (i * 1.5) for i in range(30)]
    snapshots = []
    for index, price in enumerate(prices):
        spread = max(price * 0.0005, 0.0001)
        snapshots.append(
            MarketSnapshot(
                symbol="BTCUSD",
                timestamp=start + timedelta(hours=index),
                price=price,
                volume=1000 + index * 10,
                bid=round(price - spread, 4),
                ask=round(price + spread, 4),
                source="fixture",
                interval_minutes=60,
            )
        )
    return snapshots


def _build_series(
    symbol: str,
    prices: list[float],
    start: datetime,
    *,
    step_minutes: int = 60,
    interval_minutes: int = 60,
):
    from skadooch.schemas.models import MarketSnapshot

    snapshots = []
    for index, price in enumerate(prices):
        spread = max(price * 0.0005, 0.0001)
        snapshots.append(
            MarketSnapshot(
                symbol=symbol,
                timestamp=start + timedelta(minutes=index * step_minutes),
                price=price,
                volume=5_000 + index * 50,
                bid=round(price - spread, 4),
                ask=round(price + spread, 4),
                source="fixture",
                interval_minutes=interval_minutes,
                open=round(price * 0.997, 6),
                high=round(price * 1.004, 6),
                low=round(price * 0.994, 6),
            )
        )
    return snapshots


@pytest.fixture
def bullish_basket_snapshots():
    start = datetime(2026, 3, 29, 9, 0, tzinfo=UTC)
    return {
        "BTCUSD": _build_series("BTCUSD", [100 + i * 1.5 for i in range(30)], start),
        "ETHUSD": _build_series("ETHUSD", [80 + i * 1.2 for i in range(30)], start),
        "SOLUSD": _build_series("SOLUSD", [50 + i * 0.8 for i in range(30)], start),
    }


@pytest.fixture
def expanded_bullish_basket_snapshots():
    start = datetime(2026, 3, 29, 9, 0, tzinfo=UTC)
    return {
        "BTCUSD": _build_series("BTCUSD", [100 + i * 1.5 for i in range(30)], start),
        "ETHUSD": _build_series("ETHUSD", [80 + i * 1.2 for i in range(30)], start),
        "SOLUSD": _build_series("SOLUSD", [50 + i * 0.8 for i in range(30)], start),
        "ADAUSD": _build_series("ADAUSD", [1.0 + i * 0.02 for i in range(30)], start),
        "XRPUSD": _build_series("XRPUSD", [0.5 + i * 0.01 for i in range(30)], start),
    }


@pytest.fixture
def bearish_basket_snapshots():
    start = datetime(2026, 3, 29, 9, 0, tzinfo=UTC)
    return {
        "BTCUSD": _build_series("BTCUSD", [115 - i * 1.5 for i in range(30)], start),
        "ETHUSD": _build_series("ETHUSD", [102 - i * 1.2 for i in range(30)], start),
        "SOLUSD": _build_series("SOLUSD", [61 - i * 0.8 for i in range(30)], start),
    }


@pytest.fixture
def choppy_basket_snapshots():
    start = datetime(2026, 3, 29, 9, 0, tzinfo=UTC)
    return {
        "BTCUSD": _build_series("BTCUSD", [100.0 + (i % 2) * 0.01 for i in range(30)], start),
        "ETHUSD": _build_series("ETHUSD", [80.0 + (i % 2) * 0.01 for i in range(30)], start),
        "SOLUSD": _build_series("SOLUSD", [50.0 + (i % 2) * 0.01 for i in range(30)], start),
    }


@pytest.fixture
def dual_timeframe_market():
    from skadooch.schemas.models import SymbolMarketWindow

    regime_start = datetime(2026, 3, 29, 11, 0, tzinfo=UTC)
    execution_start = datetime(2026, 3, 29, 20, 25, tzinfo=UTC)

    return {
        "BTCUSD": SymbolMarketWindow(
            regime=_build_series(
                "BTCUSD",
                [100 + i * 1.5 for i in range(30)],
                regime_start,
                interval_minutes=60,
            ),
            execution=_build_series(
                "BTCUSD",
                [115.0 + i * 0.2 for i in range(30)],
                execution_start,
                step_minutes=5,
                interval_minutes=5,
            ),
            order_book_imbalance=0.22,
        ),
        "ETHUSD": SymbolMarketWindow(
            regime=_build_series(
                "ETHUSD",
                [80 + i * 1.2 for i in range(30)],
                regime_start,
                interval_minutes=60,
            ),
            execution=_build_series(
                "ETHUSD",
                [91.0 + i * 0.1 for i in range(30)],
                execution_start,
                step_minutes=5,
                interval_minutes=5,
            ),
            order_book_imbalance=0.12,
        ),
        "SOLUSD": SymbolMarketWindow(
            regime=_build_series(
                "SOLUSD",
                [50 - i * 0.5 for i in range(30)],
                regime_start,
                interval_minutes=60,
            ),
            execution=_build_series(
                "SOLUSD",
                [46.0 - i * 0.1 for i in range(30)],
                execution_start,
                step_minutes=5,
                interval_minutes=5,
            ),
            order_book_imbalance=-0.15,
        ),
    }


@pytest.fixture
def temp_paths() -> dict[str, Path]:
    root = Path.cwd() / "test_runtime" / uuid4().hex
    root.mkdir(parents=True, exist_ok=True)
    return {
        "db_path": root / "ledger.sqlite",
        "artifact_dir": root / "artifacts",
        "report_dir": root / "reports",
    }
