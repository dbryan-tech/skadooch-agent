from __future__ import annotations

from datetime import UTC, datetime

from skadooch.execution.paper import InMemoryPaperBroker
from skadooch.schemas.models import MarketSnapshot


def test_paper_broker_uses_half_spread_plus_impact_with_cap():
    broker = InMemoryPaperBroker(fee_rate=0.0, impact_bps=3.0, max_slippage_bps=25.0)
    market = MarketSnapshot(
        symbol="BTCUSD",
        timestamp=datetime(2026, 3, 30, 10, 0, tzinfo=UTC),
        price=100.0,
        volume=10_000.0,
        bid=99.9,
        ask=100.1,
        source="fixture",
        interval_minutes=5,
        open=99.8,
        high=100.4,
        low=99.7,
    )

    execution = broker.execute("buy", "BTCUSD", 1.0, market)

    assert execution.fill_price == 100.13
    assert execution.slippage_paid == 0.13
    assert execution.raw["applied_slippage_bps"] == 13.0
