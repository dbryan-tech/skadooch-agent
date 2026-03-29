from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest


@pytest.fixture
def sample_snapshots():
    from skadooch.schemas.models import MarketSnapshot

    start = datetime(2026, 3, 29, 9, 0, tzinfo=UTC)
    prices = [100.0, 102.0, 104.0, 106.0, 108.0, 105.0, 109.0, 112.0]
    return [
        MarketSnapshot(
            symbol="BTCUSD",
            timestamp=start + timedelta(hours=index),
            price=price,
            volume=1000 + index * 10,
            bid=price - 0.1,
            ask=price + 0.1,
            source="fixture",
            interval_minutes=60,
        )
        for index, price in enumerate(prices)
    ]


def _build_series(symbol: str, prices: list[float], start: datetime):
    from skadooch.schemas.models import MarketSnapshot

    return [
        MarketSnapshot(
            symbol=symbol,
            timestamp=start + timedelta(hours=index),
            price=price,
            volume=5_000 + index * 50,
            bid=round(price - 0.2, 4),
            ask=round(price + 0.2, 4),
            source="fixture",
            interval_minutes=60,
        )
        for index, price in enumerate(prices)
    ]


@pytest.fixture
def bullish_basket_snapshots():
    start = datetime(2026, 3, 29, 9, 0, tzinfo=UTC)
    return {
        "BTCUSD": _build_series("BTCUSD", [100, 101, 103, 106, 109, 107, 111, 115], start),
        "ETHUSD": _build_series("ETHUSD", [80, 82, 85, 89, 93, 91, 96, 102], start),
        "SOLUSD": _build_series("SOLUSD", [50, 51, 52, 54, 56, 55, 58, 61], start),
    }


@pytest.fixture
def bearish_basket_snapshots():
    start = datetime(2026, 3, 29, 9, 0, tzinfo=UTC)
    return {
        "BTCUSD": _build_series("BTCUSD", [115, 113, 110, 107, 103, 101, 98, 95], start),
        "ETHUSD": _build_series("ETHUSD", [102, 100, 97, 94, 90, 88, 85, 83], start),
        "SOLUSD": _build_series("SOLUSD", [61, 60, 58, 56, 54, 52, 50, 48], start),
    }


@pytest.fixture
def choppy_basket_snapshots():
    start = datetime(2026, 3, 29, 9, 0, tzinfo=UTC)
    return {
        "BTCUSD": _build_series("BTCUSD", [100, 101, 100, 101, 100, 101, 100, 101], start),
        "ETHUSD": _build_series("ETHUSD", [80, 81, 80, 81, 80, 81, 80, 81], start),
        "SOLUSD": _build_series("SOLUSD", [50, 49.5, 50, 49.5, 50, 49.5, 50, 49.5], start),
    }


@pytest.fixture
def temp_paths(tmp_path: Path):
    return {
        "db_path": tmp_path / "ledger.sqlite",
        "artifact_dir": tmp_path / "artifacts",
        "report_dir": tmp_path / "reports",
    }
