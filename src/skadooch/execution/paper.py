"""Paper trading broker with realistic fee and slippage accounting."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from skadooch.schemas.models import ExecutionResult, MarketSnapshot


@dataclass(slots=True)
class InMemoryPaperBroker:
    fee_rate: float = 0.0012  # down from 0.0018 — Maker limit order fee
    maker_fill_prob: float = 0.85 # 85% of standard orders filled at maker limit
    impact_bps: float = 0.0  # limit orders don't cross spread
    max_slippage_bps: float = 2.0  # minimal slippage on limit fills

    def initialize(self, starting_balance: float = 50_000) -> None:
        pass

    def refresh_dead_man_switch(self) -> None:
        pass

    def execute(self, side: str, symbol: str, quantity: float, market: MarketSnapshot) -> ExecutionResult:
        # Simulate Maker limit order placement at mid-price to capture spread constraint
        if market.ask > market.bid > 0:
            reference_price = (market.ask + market.bid) / 2
        else:
            if side == "buy":
                reference_price = market.ask if market.ask > 0 else market.price
            else:
                reference_price = market.bid if market.bid > 0 else market.price

        applied_slippage_bps = self._applied_slippage_bps(market, reference_price)
        
        if reference_price <= 0.0:
            return ExecutionResult(
                execution_id=f"paper-{uuid4().hex[:12]}",
                mode="paper",
                accepted=False,
                symbol=symbol,
                side=side,
                quantity=quantity,
                fill_price=0.0,
                notional=0.0,
                timestamp=datetime.now(UTC),
                reference=f"paper-invalid-{uuid4().hex[:8]}",
                fee_paid=0.0,
                slippage_paid=0.0,
                applied_slippage_bps=0.0,
                raw={"error": "reference price is 0.0 (data missing)", "market": {"ask": market.ask, "bid": market.bid, "price": market.price}},
            )

        # Limit Orders typically execute at reference or slightly better
        slippage_multiplier = 1 + (applied_slippage_bps / 10_000) if side == "buy" else 1 - (applied_slippage_bps / 10_000)
        fill_price = round(reference_price * slippage_multiplier, 6)
        
        gross_notional = round(fill_price * quantity, 2)
        # Maker fee applied
        fee_paid = round(gross_notional * self.fee_rate, 2)
        slippage_paid = round(abs(fill_price - reference_price) * quantity, 2)

        if side == "buy":
            notional = round(gross_notional + fee_paid, 2)
        else:
            notional = round(gross_notional - fee_paid, 2)

        return ExecutionResult(
            execution_id=f"paper-{uuid4().hex[:12]}",
            mode="paper",
            accepted=True,
            symbol=symbol,
            side=side,
            quantity=round(quantity, 6),
            fill_price=fill_price,
            notional=notional,
            timestamp=datetime.now(UTC),
            reference=f"paper-order-{uuid4().hex[:8]}",
            fee_paid=fee_paid,
            slippage_paid=slippage_paid,
            applied_slippage_bps=round(applied_slippage_bps, 4),
            raw={
                "fee_rate": self.fee_rate,
                "reference_price": reference_price,
                "gross_notional": gross_notional,
                "applied_slippage_bps": round(applied_slippage_bps, 4),
            },
        )

    def _applied_slippage_bps(self, market: MarketSnapshot, reference_price: float) -> float:
        if reference_price <= 0:
            return 0.0
        half_spread = 0.0
        if market.ask > 0 and market.bid > 0 and market.ask >= market.bid:
            mid_price = (market.ask + market.bid) / 2
            if mid_price > 0:
                half_spread = ((market.ask - market.bid) / 2) / mid_price * 10_000
        return round(min(max(half_spread + self.impact_bps, 0.0), self.max_slippage_bps), 4)
