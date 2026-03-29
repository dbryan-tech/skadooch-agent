"""Live execution via Kraken CLI.

Executes real or paper trades through the Kraken CLI binary.
Handles order placement, confirmation, and dead man's switch management.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from skadooch.data.kraken import KrakenCliClient, KrakenCliError
from skadooch.schemas.models import ExecutionResult, MarketSnapshot

logger = logging.getLogger("skadooch.execution.live")


@dataclass(slots=True)
class KrakenLiveExecutor:
    """Executes trades through Kraken CLI (paper or live mode)."""

    client: KrakenCliClient
    mode: str = "paper"  # "paper" or "live"
    dead_man_switch_seconds: int = 300  # 5 minutes
    fee_rate: float = 0.0026  # Kraken Starter tier

    def initialize(self, starting_balance: float = 10_000) -> None:
        """Initialize paper trading session if in paper mode."""
        if self.mode == "paper":
            try:
                result = self.client.paper_init(balance=starting_balance)
                logger.info("paper trading initialized: %s", result)
            except KrakenCliError as exc:
                logger.warning("paper init failed (may already be initialized): %s", exc)

    def execute(
        self,
        side: str,
        symbol: str,
        quantity: float,
        market: MarketSnapshot,
        order_type: str = "market",
        limit_price: float | None = None,
    ) -> ExecutionResult:
        """Execute a trade via Kraken CLI."""
        now = datetime.now(UTC)
        execution_id = f"{self.mode}-{uuid4().hex[:12]}"

        try:
            if self.mode == "paper":
                result = self._paper_trade(side, symbol, quantity, order_type, limit_price)
            else:
                result = self._live_trade(side, symbol, quantity, order_type, limit_price)

            price = market.ask if side == "buy" else market.bid
            gross_notional = round(price * quantity, 2)
            fee = round(gross_notional * self.fee_rate, 2)
            notional = round(gross_notional + fee, 2) if side == "buy" else round(gross_notional - fee, 2)

            logger.info(
                "[%s] %s %s %.6f %s @ %.2f (notional=%.2f, fee=%.2f)",
                self.mode.upper(), side.upper(), symbol, quantity,
                order_type, price, notional, fee,
            )

            return ExecutionResult(
                execution_id=execution_id,
                mode=self.mode,
                accepted=True,
                symbol=symbol,
                side=side,
                quantity=quantity,
                fill_price=price,
                notional=notional,
                timestamp=now,
                reference=result.get("txid", result.get("order_id", execution_id)),
                raw=result,
            )

        except KrakenCliError as exc:
            logger.error("[%s] trade failed: %s (category=%s)", self.mode.upper(), exc, exc.category)
            return ExecutionResult(
                execution_id=execution_id,
                mode=self.mode,
                accepted=False,
                symbol=symbol,
                side=side,
                quantity=quantity,
                fill_price=0.0,
                notional=0.0,
                timestamp=now,
                reference=f"error-{exc.category}",
                raw={"error": str(exc), "category": exc.category},
            )

    def refresh_dead_man_switch(self) -> None:
        """Reset the dead man's switch timer.

        In live mode, this ensures all open orders are cancelled if
        the agent stops sending heartbeats (e.g., crash, network failure).
        """
        if self.mode == "live":
            try:
                self.client.cancel_after(self.dead_man_switch_seconds)
                logger.debug("dead man's switch refreshed (%ds)", self.dead_man_switch_seconds)
            except KrakenCliError as exc:
                logger.warning("failed to refresh dead man's switch: %s", exc)

    def get_portfolio_status(self) -> dict:
        """Get current portfolio status from Kraken."""
        try:
            if self.mode == "paper":
                return self.client.paper_status()
            else:
                return self.client.balance()
        except KrakenCliError as exc:
            logger.warning("failed to get portfolio status: %s", exc)
            return {}

    def _paper_trade(
        self, side: str, symbol: str, quantity: float,
        order_type: str, limit_price: float | None,
    ) -> dict:
        if side == "buy":
            return self.client.paper_buy(symbol, quantity, order_type, limit_price)
        else:
            return self.client.paper_sell(symbol, quantity, order_type, limit_price)

    def _live_trade(
        self, side: str, symbol: str, quantity: float,
        order_type: str, limit_price: float | None,
    ) -> dict:
        if side == "buy":
            return self.client.order_buy(symbol, quantity, order_type, limit_price)
        else:
            return self.client.order_sell(symbol, quantity, order_type, limit_price)
