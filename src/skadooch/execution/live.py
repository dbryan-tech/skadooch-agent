"""Live execution via Kraken CLI with smart order handling."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from skadooch.data.kraken import KrakenCliClient, KrakenCliError
from skadooch.schemas.models import ExecutionResult, MarketSnapshot

logger = logging.getLogger("skadooch.execution.live")


@dataclass(slots=True)
class KrakenLiveExecutor:
    """Executes paper or live orders through the Kraken CLI."""

    client: KrakenCliClient
    mode: str = "paper"
    dead_man_switch_seconds: int = 300
    fee_rate: float = 0.0026
    limit_wait_seconds: float = 5.0
    poll_interval_seconds: float = 1.0
    twap_notional_threshold: float = 5_000.0
    twap_slices: int = 3
    twap_duration_seconds: float = 60.0
    retry_attempts: int = 2
    # Dynamic fee tracking
    _fee_history: list = None  # type: ignore[assignment]
    _avg_fee_rate: float = 0.0026

    def __post_init__(self) -> None:
        object.__setattr__(self, '_fee_history', [])
        object.__setattr__(self, '_avg_fee_rate', self.fee_rate)

    def initialize(self, starting_balance: float = 10_000) -> None:
        if self.mode != "paper":
            return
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
        now = datetime.now(UTC)
        execution_id = f"{self.mode}-{uuid4().hex[:12]}"

        try:
            if quantity <= 0:
                raise KrakenCliError("quantity must be positive", category="validation")

            if order_type == "market" and self._notional(quantity, market) >= self.twap_notional_threshold and self.twap_slices > 1:
                fills = [self._execute_single(side, symbol, slice_quantity, market, limit_price=limit_price) for slice_quantity in self._twap_quantities(quantity)]
                return self._combine_slice_results(execution_id, side, symbol, quantity, now, fills)

            result = self._execute_single(side, symbol, quantity, market, limit_price=limit_price)
            result.execution_id = execution_id
            result.timestamp = now
            return result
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
        if self.mode != "live":
            return
        try:
            self.client.cancel_after(self.dead_man_switch_seconds)
            logger.debug("dead man's switch refreshed (%ds)", self.dead_man_switch_seconds)
        except KrakenCliError as exc:
            logger.warning("failed to refresh dead man's switch: %s", exc)

    def get_portfolio_status(self) -> dict:
        try:
            if self.mode == "paper":
                if hasattr(self.client, "paper_balance"):
                    return self.client.paper_balance()
                return {}
            return self.client.balance()
        except KrakenCliError as exc:
            logger.warning("failed to get portfolio status: %s", exc)
            return {}

    def select_order_type(self, regime: str, entry_trigger: str) -> str:
        """QUALITY: Regime-aware order type selection.
        
        Mean-reversion entries → limit orders for better fills
        Breakout entries → market orders for speed
        Everything else → limit with market fallback (default)
        """
        # Breakout-style entries: speed matters more than price improvement
        if entry_trigger in {"breakout", "bb_squeeze_breakout", "short_breakout"}:
            return "market"
        # Mean reversion: price improvement matters, we're fading the move
        if entry_trigger in {"mean_reversion", "oversold_bounce", "support_bounce"}:
            return "limit"
        # Trending regimes with momentum: use market to not miss the move
        if regime in {"trending_up", "trending_down"} and entry_trigger in {"momentum_continuation"}:
            return "market"
        # Default: limit with market fallback
        return "limit"

    def _update_fee_tracking(self, fill: ExecutionResult) -> None:
        """QUALITY: Track actual fees to dynamically adjust fee estimates."""
        if fill.accepted and fill.notional > 0 and fill.fee_paid > 0:
            actual_rate = fill.fee_paid / fill.notional
            fee_history = object.__getattribute__(self, '_fee_history')
            fee_history.append(actual_rate)
            # Keep last 50 trades
            if len(fee_history) > 50:
                fee_history.pop(0)
            avg = sum(fee_history) / len(fee_history)
            object.__setattr__(self, '_avg_fee_rate', round(avg, 6))
            self.fee_rate = round(avg, 6)

    def _execute_single(
        self,
        side: str,
        symbol: str,
        quantity: float,
        market: MarketSnapshot,
        *,
        limit_price: float | None = None,
    ) -> ExecutionResult:
        limit_price = limit_price or self._mid_price(market)
        limit_result = self._submit_order(side, symbol, quantity, "limit", limit_price)
        if self._has_fill(limit_result):
            return self._build_fill(side, symbol, quantity, market, limit_result)

        order_id = str(limit_result.get("order_id", limit_result.get("txid", "")))
        if order_id and self._wait_for_order_fill(order_id):
            return self._build_fill(side, symbol, quantity, market, limit_result)

        market_result = self._submit_order(side, symbol, quantity, "market", None)
        return self._build_fill(side, symbol, quantity, market, market_result)

    def _submit_order(
        self,
        side: str,
        symbol: str,
        quantity: float,
        order_type: str,
        price: float | None,
    ) -> dict[str, Any]:
        last_error: KrakenCliError | None = None
        for _ in range(self.retry_attempts):
            try:
                if self.mode == "paper":
                    return self._paper_trade(side, symbol, quantity, order_type, price)
                return self._live_trade(side, symbol, quantity, order_type, price)
            except KrakenCliError as exc:
                last_error = exc
                time.sleep(0.25)
        if last_error is None:
            raise KrakenCliError("unknown execution failure", category="unknown")
        raise last_error

    def _build_fill(
        self,
        side: str,
        symbol: str,
        quantity: float,
        market: MarketSnapshot,
        result: dict[str, Any],
    ) -> ExecutionResult:
        reference_price = market.ask if side == "buy" else market.bid
        fill_price = self._reported_fill_price(result, fallback=reference_price)
        gross_notional = round(fill_price * quantity, 2)
        fee = round(gross_notional * self.fee_rate, 2)
        notional = round(gross_notional + fee, 2) if side == "buy" else round(gross_notional - fee, 2)
        slippage_paid = round(abs(fill_price - reference_price) * quantity, 2)
        return ExecutionResult(
            execution_id=f"{self.mode}-{uuid4().hex[:12]}",
            mode=self.mode,
            accepted=True,
            symbol=symbol,
            side=side,
            quantity=round(quantity, 6),
            fill_price=fill_price,
            notional=notional,
            timestamp=datetime.now(UTC),
            reference=str(result.get("txid", result.get("order_id", ""))) or f"{self.mode}-{uuid4().hex[:8]}",
            fee_paid=fee,
            slippage_paid=slippage_paid,
            raw=result,
        )

    def _wait_for_order_fill(self, order_id: str) -> bool:
        deadline = time.monotonic() + max(self.limit_wait_seconds, 0.0)
        if self.limit_wait_seconds <= 0:
            open_orders = self._open_orders_payload()
            return not self._order_open(open_orders, order_id)

        while time.monotonic() <= deadline:
            open_orders = self._open_orders_payload()
            if not self._order_open(open_orders, order_id):
                return True
            time.sleep(max(self.poll_interval_seconds, 0.0))
        return False

    def _open_orders_payload(self) -> dict[str, Any]:
        method_name = "paper_orders" if self.mode == "paper" else "open_orders"
        bound = getattr(self.client, method_name, None)
        if callable(bound):
            return bound()
        method = getattr(type(self.client), method_name, None)
        if callable(method):
            return method(self.client)
        return {"open": []}

    @staticmethod
    def _order_open(payload: dict[str, Any], order_id: str) -> bool:
        open_orders = payload.get("open", [])
        if isinstance(open_orders, dict):
            return order_id in open_orders
        if isinstance(open_orders, list):
            for order in open_orders:
                if isinstance(order, dict) and str(order.get("order_id", order.get("txid", ""))) == order_id:
                    return True
        return False

    @staticmethod
    def _has_fill(result: dict[str, Any]) -> bool:
        return any(
            key in result
            for key in ("fill_price", "avg_price", "price", "avg_execution_price")
        ) or bool(result.get("fills"))

    @staticmethod
    def _reported_fill_price(result: dict[str, Any], fallback: float) -> float:
        candidates: list[Any] = [
            result.get("fill_price"),
            result.get("avg_price"),
            result.get("price"),
            result.get("avg_execution_price"),
        ]
        fills = result.get("fills")
        if isinstance(fills, list) and fills:
            last_fill = fills[-1]
            if isinstance(last_fill, dict):
                candidates.extend(
                    [
                        last_fill.get("price"),
                        last_fill.get("fill_price"),
                        last_fill.get("avg_price"),
                    ]
                )
        for candidate in candidates:
            try:
                parsed = float(candidate)
            except (TypeError, ValueError):
                continue
            if parsed > 0:
                return round(parsed, 6)
        return round(fallback, 6)

    def _twap_quantities(self, quantity: float) -> list[float]:
        slices = max(1, self.twap_slices)
        base = round(quantity / slices, 6)
        quantities = [base for _ in range(slices)]
        remainder = round(quantity - sum(quantities), 6)
        if quantities:
            quantities[-1] = round(quantities[-1] + remainder, 6)
        interval = self.twap_duration_seconds / max(slices - 1, 1) if slices > 1 else 0.0
        if interval > 0:
            for _ in range(slices - 1):
                time.sleep(interval)
        return quantities

    def _combine_slice_results(
        self,
        execution_id: str,
        side: str,
        symbol: str,
        quantity: float,
        timestamp: datetime,
        fills: list[ExecutionResult],
    ) -> ExecutionResult:
        accepted = all(fill.accepted for fill in fills)
        total_notional = round(sum(fill.notional for fill in fills), 2)
        total_fee = round(sum(fill.fee_paid for fill in fills), 2)
        total_slippage = round(sum(fill.slippage_paid for fill in fills), 2)
        weighted_fill = round(sum(fill.fill_price * fill.quantity for fill in fills) / max(quantity, 1e-9), 6)
        raw = {"slices": [fill.raw for fill in fills]}
        reference = ",".join(fill.reference for fill in fills if fill.reference)
        return ExecutionResult(
            execution_id=execution_id,
            mode=self.mode,
            accepted=accepted,
            symbol=symbol,
            side=side,
            quantity=round(quantity, 6),
            fill_price=weighted_fill,
            notional=total_notional,
            timestamp=timestamp,
            reference=reference or execution_id,
            fee_paid=total_fee,
            slippage_paid=total_slippage,
            raw=raw,
        )

    @staticmethod
    def _mid_price(market: MarketSnapshot) -> float:
        if market.ask > 0 and market.bid > 0 and market.ask >= market.bid:
            return round((market.ask + market.bid) / 2, 6)
        return round(market.price, 6)

    @staticmethod
    def _notional(quantity: float, market: MarketSnapshot) -> float:
        return quantity * max(market.price, market.ask, market.bid)

    def _paper_trade(
        self,
        side: str,
        symbol: str,
        quantity: float,
        order_type: str,
        limit_price: float | None,
    ) -> dict[str, Any]:
        if side == "buy":
            return self.client.paper_buy(symbol, quantity, order_type, limit_price)
        return self.client.paper_sell(symbol, quantity, order_type, limit_price)

    def _live_trade(
        self,
        side: str,
        symbol: str,
        quantity: float,
        order_type: str,
        limit_price: float | None,
    ) -> dict[str, Any]:
        if side == "buy":
            return self.client.order_buy(symbol, quantity, order_type, limit_price)
        return self.client.order_sell(symbol, quantity, order_type, limit_price)
