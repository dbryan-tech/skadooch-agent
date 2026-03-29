from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from skadooch.schemas.models import ExecutionResult, MarketSnapshot


@dataclass(slots=True)
class InMemoryPaperBroker:
    fee_rate: float = 0.0026

    def execute(self, side: str, symbol: str, quantity: float, market: MarketSnapshot) -> ExecutionResult:
        price = market.ask if side == "buy" else market.bid
        gross_notional = round(price * quantity, 2)
        fee = round(gross_notional * self.fee_rate, 2)
        notional = round(gross_notional + fee, 2) if side == "buy" else round(gross_notional - fee, 2)

        return ExecutionResult(
            execution_id=f"paper-{uuid4().hex[:12]}",
            mode="paper",
            accepted=True,
            symbol=symbol,
            side=side,
            quantity=quantity,
            fill_price=price,
            notional=notional,
            timestamp=datetime.now(UTC),
            reference=f"paper-order-{uuid4().hex[:8]}",
            raw={"fee": fee, "gross_notional": gross_notional},
        )
