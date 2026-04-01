"""MetaTrader 5 execution logic."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from skadooch.data.mt5 import MT5Client, MT5Error
from skadooch.schemas.models import ExecutionResult, MarketSnapshot

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

logger = logging.getLogger("skadooch.execution.mt5")


@dataclass(slots=True)
class MT5Executor:
    """Executes trades through the MetaTrader 5 terminal."""

    client: MT5Client
    mode: str = "mt5-paper" # Or mt5-live
    fee_rate: float = 0.0001 # MT5 fees/spread vary by broker, setting a minor default
    
    def initialize(self, starting_balance: float = 10_000) -> None:
        self.client.initialize()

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
                raise MT5Error("quantity must be positive")
                
            if mt5 is None:
                raise MT5Error("MetaTrader5 package not available")

            self.client.initialize()

            # Prepare MT5 order request structure
            action = mt5.TRADE_ACTION_DEAL
            mt5_order_type = mt5.ORDER_TYPE_BUY if side.lower() == "buy" else mt5.ORDER_TYPE_SELL

            # MT5 handles prices from symbol_info_tick, or we can use our snapshot
            price = market.ask if side.lower() == "buy" else market.bid

            resolve_symbol = getattr(self.client, "resolve_symbol", None)
            resolved_symbol = resolve_symbol(symbol) if callable(resolve_symbol) else symbol
            resolved_symbol = resolved_symbol or symbol
            symbol_info = mt5.symbol_info(resolved_symbol)
            if symbol_info is None:
                raise MT5Error(f"{symbol} not found in MT5")

            # MetaTrader exposes symbol filling support as broker capability flags.
            # Convert that into the order-level filling enum expected by order_send().
            filling_mode = self._resolve_filling_mode(symbol_info)

            # Some brokers might require specific volume steps
            contract_size = getattr(symbol_info, "trade_contract_size", 100000.0)
            if contract_size <= 0:
                contract_size = 100000.0

            raw_lot = quantity / contract_size
            step = getattr(symbol_info, "volume_step", 0.01)
            if step <= 0:
                step = 0.01

            lot = self._normalize_lot(raw_lot, symbol_info)
            if lot <= 0:
                raise MT5Error(f"calculated lot size is too small for MT5 execution (quantity: {quantity})")

            existing_positions = list(mt5.positions_get(symbol=resolved_symbol) or [])
            if len(existing_positions) > 1:
                raise MT5Error(f"multiple MT5 positions exist for {resolved_symbol}; refusing autonomous trade")

            request = {
                "action": action,
                "symbol": resolved_symbol,
                "volume": lot,
                "type": mt5_order_type,
                "price": price,
                "deviation": 20, # Slippage tolerance in points
                "magic": 234000,
                "comment": "Skadooch AI Trade",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": filling_mode,
            }

            if existing_positions:
                existing = existing_positions[0]
                existing_side = "buy" if existing.type == mt5.POSITION_TYPE_BUY else "sell"
                if existing_side == side.lower():
                    raise MT5Error(f"existing MT5 position already open for {resolved_symbol}; one position per symbol is enforced")

                close_volume = self._normalize_lot(min(raw_lot, float(existing.volume)), symbol_info)
                if close_volume <= 0:
                    raise MT5Error(f"calculated close lot is too small for {resolved_symbol}")

                request["position"] = int(existing.ticket)
                request["volume"] = close_volume

            logger.info("Sending MT5 order: %s", request)

            # MT5 Execution
            result = mt5.order_send(request)

            if result is None:
                error = mt5.last_error()
                raise MT5Error(f"mt5.order_send failed: {error}")

            if result.retcode != mt5.TRADE_RETCODE_DONE:
                raise MT5Error(f"MT5 order rejected, retcode: {result.retcode}, comment: {getattr(result, 'comment', 'none')}")

            fill_price = result.price
            notional = round(fill_price * quantity, 2)

            return ExecutionResult(
                execution_id=execution_id,
                mode=self.mode,
                accepted=True,
                symbol=resolved_symbol,
                side=side,
                quantity=round(quantity, 6),
                fill_price=fill_price,
                notional=notional,
                timestamp=now,
                reference=str(result.order), 
                fee_paid=0.0, # Commissions are usually handled separately in MT5 account history
                slippage_paid=round(abs(fill_price - price) * quantity, 2),
                raw={
                    "retcode": result.retcode,
                    "deal": getattr(result, "deal", 0),
                    "order": getattr(result, "order", 0),
                    "comment": getattr(result, "comment", ""),
                    "requested_lot": lot,
                    "filled_lot": request["volume"],
                    "position_ticket": request.get("position"),
                    "contract_size": contract_size,
                    "type_filling": request["type_filling"],
                },
            )

        except MT5Error as exc:
            logger.error("[%s] MT5 trade failed: %s", self.mode.upper(), exc)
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
                reference="error-mt5",
                raw={"error": str(exc)},
            )

    @staticmethod
    def _normalize_lot(raw_lot: float, symbol_info: Any) -> float:
        step = getattr(symbol_info, "volume_step", 0.01) or 0.01
        min_volume = getattr(symbol_info, "volume_min", step) or step
        max_volume = getattr(symbol_info, "volume_max", max(min_volume, step)) or max(min_volume, step)
        rounded = round(raw_lot / step) * step
        if rounded <= 0:
            return 0.0
        rounded = max(min_volume, min(max_volume, rounded))
        precision = 0
        step_string = f"{step:.8f}".rstrip("0")
        if "." in step_string:
            precision = len(step_string.split(".", 1)[1])
        return float(round(rounded, precision))

    @staticmethod
    def _resolve_filling_mode(symbol_info: Any) -> int:
        raw_mode = int(getattr(symbol_info, "filling_mode", 0) or 0)
        trade_exemode = getattr(symbol_info, "trade_exemode", None)

        # Headway reports symbol filling support as a bitmask where 1=FOK, 2=IOC, 4=BOC.
        # Prefer IOC for market-execution symbols when available, otherwise FOK.
        if raw_mode & 2:
            return mt5.ORDER_FILLING_IOC
        if raw_mode & 1 or raw_mode == 0:
            return mt5.ORDER_FILLING_FOK
        if raw_mode & 4 and hasattr(mt5, "ORDER_FILLING_BOC"):
            return mt5.ORDER_FILLING_BOC
        if trade_exemode != 2 and hasattr(mt5, "ORDER_FILLING_RETURN"):
            return mt5.ORDER_FILLING_RETURN
        return mt5.ORDER_FILLING_FOK

    def get_portfolio_status(self) -> dict:
        """Fetch current balance and positions from MT5 terminal."""
        try:
            self.client.initialize()
            info = mt5.account_info()
            terminal = mt5.terminal_info()
            if info is None:
                return {}

            # Map MT5 account info to Skadooch format
            can_trade = bool(getattr(info, "trade_allowed", False)) and bool(getattr(info, "trade_expert", False))
            if terminal is not None:
                can_trade = can_trade and bool(getattr(terminal, "trade_allowed", False)) and not bool(getattr(terminal, "tradeapi_disabled", False))

            status = {
                "connected": True,
                "can_trade": can_trade,
                "read_only": not can_trade,
                "balance": float(info.balance),
                "equity": float(info.equity),
                "margin": float(info.margin),
                "margin_free": float(info.margin_free),
                "positions": {},
                "position_details": {},
                "closed_trades": [],
                "broker": {
                    "account_login": getattr(info, "login", None),
                    "trade_allowed": bool(getattr(info, "trade_allowed", False)),
                    "trade_expert": bool(getattr(info, "trade_expert", False)),
                    "leverage": getattr(info, "leverage", None),
                    "margin_mode": getattr(info, "margin_mode", None),
                    "terminal_trade_allowed": bool(getattr(terminal, "trade_allowed", False)) if terminal is not None else False,
                    "tradeapi_disabled": bool(getattr(terminal, "tradeapi_disabled", False)) if terminal is not None else True,
                },
            }

            # Fetch open positions
            positions = mt5.positions_get()
            if positions:
                for p in positions:
                    symbol = p.symbol
                    # Standardize quantity (volume in MT5 is lots, we use base units in skadooch for consistency)
                    contract_size = 100000.0
                    symbol_info = mt5.symbol_info(symbol)
                    if symbol_info:
                        contract_size = getattr(symbol_info, "trade_contract_size", 100000.0)
                    
                    # Store as quantity (positive for buy, negative for sell)
                    qty = float(p.volume) * contract_size
                    if p.type == mt5.POSITION_TYPE_SELL:
                        qty = -qty

                    status["positions"][symbol] = status["positions"].get(symbol, 0.0) + qty
                    details = status["position_details"].setdefault(symbol, {"tickets": []})
                    details["tickets"].append(int(getattr(p, "ticket", 0)))
                    details["lot_volume"] = float(getattr(p, "volume", 0.0) or 0.0)
                    details["contract_size"] = float(contract_size)
                    details["side"] = "sell" if p.type == mt5.POSITION_TYPE_SELL else "buy"
                    details["ticket"] = int(getattr(p, "ticket", 0))
                    details["symbol_trade_mode"] = getattr(symbol_info, "trade_mode", None) if symbol_info else None
                    details["price_open"] = float(getattr(p, "price_open", 0.0) or 0.0)
                    details["opened_by_agent"] = str(getattr(p, "comment", "")).startswith("Skadooch")
                    details["multiple_tickets"] = len(details["tickets"]) > 1

            history_deals_get = getattr(mt5, "history_deals_get", None)
            if callable(history_deals_get):
                history_from = datetime.now(UTC) - timedelta(days=2)
                deals = history_deals_get(history_from, datetime.now(UTC)) or []
                for deal in deals:
                    entry = getattr(deal, "entry", None)
                    if entry not in {1, 2, 3}:
                        continue
                    realized_pnl = float(getattr(deal, "profit", 0.0) or 0.0)
                    realized_pnl += float(getattr(deal, "commission", 0.0) or 0.0)
                    realized_pnl += float(getattr(deal, "swap", 0.0) or 0.0)
                    deal_time = getattr(deal, "time", None)
                    closed_at = datetime.now(UTC).isoformat()
                    if deal_time is not None:
                        try:
                            closed_at = datetime.fromtimestamp(int(deal_time), UTC).isoformat()
                        except (OSError, OverflowError, ValueError, TypeError):
                            closed_at = datetime.now(UTC).isoformat()
                    status["closed_trades"].append(
                        {
                            "symbol": str(getattr(deal, "symbol", "") or ""),
                            "realized_pnl": round(realized_pnl, 2),
                            "closed_at": closed_at,
                            "position_id": int(getattr(deal, "position_id", 0) or 0),
                            "deal_id": int(getattr(deal, "ticket", 0) or 0),
                        }
                    )

            return status
        except Exception as exc:
            logger.warning("failed to get MT5 portfolio status: %s", exc)
            return {}
