"""MetaTrader 5 Client and Data Feed.

Provides structured access to Headway MT5 terminal for market data and live execution.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from skadooch.schemas.models import MarketSnapshot, SymbolMarketWindow

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

logger = logging.getLogger("skadooch.data.mt5")


SYMBOL_ALIASES: dict[str, list[str]] = {
    "SPX500": ["US500", "SPX500", "US500.cash"],
    "US500": ["US500", "SPX500", "US500.cash"],
    "NAS100": ["NAS100", "USTEC", "USTEC.cash"],
    "US30": ["US30", "DJ30", "US30.cash"],
    "GER40": ["GER40", "DE40", "GER40.cash"],
    "UK100": ["UK100", "FTSE100", "UK100.cash"],
    "XBRUSD": ["XBRUSD", "BRENT", "BRNUSD"],
    "XTIUSD": ["XTIUSD", "WTI", "USOIL"],
    "BTCUSD": ["BTCUSD", "BTCUSDm", "BTCUSD."],
    "ETHUSD": ["ETHUSD", "ETHUSDm", "ETHUSD."],
}


class MT5Error(RuntimeError):
    pass


@dataclass(slots=True)
class MT5Client:
    login: int | None = None
    password: str | None = None
    server: str | None = None
    exe_path: str | None = r"C:\Program Files\MetaTrader 5\terminal64.exe"
    _initialized: bool = field(default=False, init=False)

    def initialize(self) -> bool:
        if self._initialized:
            return True
            
        if mt5 is None:
            raise MT5Error("MetaTrader5 package is not installed. Run: pip install MetaTrader5")
            
        # Initialize MT5 connection
        # Try with explicit path first, fallback to default
        if self.exe_path:
            init_success = mt5.initialize(path=self.exe_path)
            if not init_success:
                logger.warning("MT5 initialize with explicit path failed. Trying default...")
                init_success = mt5.initialize()
        else:
            init_success = mt5.initialize()

        if not init_success:
            logger.error("MT5 initialize() failed, error code: %s", mt5.last_error())
            return False

        # If credentials provided, log in
        if self.login and self.password and self.server:
            authorized = mt5.login(self.login, password=self.password, server=self.server)
            if not authorized:
                logger.error("MT5 login failed, error code: %s", mt5.last_error())
                return False
                
        self._initialized = True
        logger.info("MT5 successfully initialized and connected to terminal")
        return True

    def shutdown(self) -> None:
        if self._initialized and mt5 is not None:
            mt5.shutdown()
            self._initialized = False

    def terminal_info(self) -> Any:
        self.initialize()
        info = mt5.terminal_info()
        if info is None:
            raise MT5Error(f"Failed to get terminal info, error: {mt5.last_error()}")
        return info

    def symbol_info(self, symbol: str) -> Any:
        self.initialize()
        resolved = self.resolve_symbol(symbol)
        if resolved is None:
            return None
        info = mt5.symbol_info(resolved)
        if info is not None and not getattr(info, "visible", False):
            mt5.symbol_select(resolved, True)
            info = mt5.symbol_info(resolved)
        return info

    def resolve_symbol(self, symbol: str) -> str | None:
        self.initialize()
        candidates = self._candidate_symbols(symbol)
        for candidate in candidates:
            info = mt5.symbol_info(candidate)
            if info is not None:
                return candidate

        symbols_get = getattr(mt5, "symbols_get", None)
        if callable(symbols_get):
            try:
                symbols = symbols_get() or []
            except Exception:
                symbols = []
            normalized = symbol.upper()
            for info in symbols:
                name = getattr(info, "name", "")
                upper_name = str(name).upper()
                if upper_name == normalized or upper_name.startswith(normalized) or upper_name.endswith(normalized):
                    return str(name)
        return None

    def inspect_symbol(self, symbol: str) -> dict[str, Any]:
        resolved = self.resolve_symbol(symbol)
        if resolved is None:
            return {
                "requested": symbol,
                "resolved": None,
                "exists": False,
                "visible": False,
                "trade_mode": None,
                "entry_allowed": False,
                "reason": "symbol not found",
            }

        info = mt5.symbol_info(resolved)
        if info is None:
            return {
                "requested": symbol,
                "resolved": resolved,
                "exists": False,
                "visible": False,
                "trade_mode": None,
                "entry_allowed": False,
                "reason": "symbol metadata unavailable",
            }

        if not getattr(info, "visible", False):
            mt5.symbol_select(resolved, True)
            info = mt5.symbol_info(resolved)

        trade_mode = getattr(info, "trade_mode", None)
        full_mode = getattr(mt5, "SYMBOL_TRADE_MODE_FULL", 4)
        disabled_mode = getattr(mt5, "SYMBOL_TRADE_MODE_DISABLED", 0)
        close_only_mode = getattr(mt5, "SYMBOL_TRADE_MODE_CLOSEONLY", 3)
        long_only_mode = getattr(mt5, "SYMBOL_TRADE_MODE_LONGONLY", 1)
        short_only_mode = getattr(mt5, "SYMBOL_TRADE_MODE_SHORTONLY", 2)

        entry_allowed = trade_mode == full_mode
        reason = None
        if trade_mode == disabled_mode:
            reason = "symbol trading disabled"
        elif trade_mode == close_only_mode:
            reason = "symbol is close-only"
        elif trade_mode in {long_only_mode, short_only_mode}:
            reason = "symbol is side-restricted"

        return {
            "requested": symbol,
            "resolved": resolved,
            "exists": True,
            "visible": bool(getattr(info, "visible", False)),
            "trade_mode": trade_mode,
            "entry_allowed": entry_allowed,
            "reason": reason,
            "contract_size": float(getattr(info, "trade_contract_size", 0.0) or 0.0),
            "volume_min": float(getattr(info, "volume_min", 0.0) or 0.0),
            "volume_max": float(getattr(info, "volume_max", 0.0) or 0.0),
            "volume_step": float(getattr(info, "volume_step", 0.0) or 0.0),
            "path": str(getattr(info, "path", "")),
        }

    def preflight(self, symbols: list[str]) -> dict[str, Any]:
        if mt5 is None:
            return {
                "connected": False,
                "authorized": False,
                "can_trade": False,
                "read_only": True,
                "reasons": ["MetaTrader5 package is not installed"],
                "symbols": {},
            }

        connected = self.initialize()
        if not connected:
            return {
                "connected": False,
                "authorized": False,
                "can_trade": False,
                "read_only": True,
                "reasons": [f"initialize failed: {mt5.last_error()}"],
                "symbols": {},
            }

        terminal = self.terminal_info()
        account = self.account_info()
        reasons: list[str] = []

        expected_login = self.login
        actual_login = getattr(account, "login", None)
        if expected_login is not None and actual_login not in {None, expected_login}:
            reasons.append(f"logged into unexpected account: {actual_login}")

        expected_server = self.server
        actual_server = getattr(account, "server", None)
        if expected_server and actual_server not in {None, expected_server}:
            reasons.append(f"logged into unexpected server: {actual_server}")

        if bool(getattr(terminal, "tradeapi_disabled", False)):
            reasons.append("terminal trade API disabled")
        if not bool(getattr(terminal, "trade_allowed", False)):
            reasons.append("terminal trading disabled")
        if not bool(getattr(account, "trade_allowed", False)):
            reasons.append("account trading disabled")
        if not bool(getattr(account, "trade_expert", False)):
            reasons.append("expert trading disabled on account")

        symbol_status = {symbol: self.inspect_symbol(symbol) for symbol in symbols}
        tradable_symbols = [name for name, status in symbol_status.items() if status.get("entry_allowed")]
        if not tradable_symbols:
            reasons.append("no entry-capable MT5 symbols resolved")

        can_trade = not reasons
        return {
            "connected": True,
            "authorized": True,
            "can_trade": can_trade,
            "read_only": not can_trade,
            "account_login": actual_login,
            "server": actual_server,
            "leverage": getattr(account, "leverage", None),
            "margin_mode": getattr(account, "margin_mode", None),
            "terminal": {
                "connected": bool(getattr(terminal, "connected", False)),
                "tradeapi_disabled": bool(getattr(terminal, "tradeapi_disabled", False)),
                "trade_allowed": bool(getattr(terminal, "trade_allowed", False)),
                "dlls_allowed": bool(getattr(terminal, "dlls_allowed", False)),
            },
            "account": {
                "trade_allowed": bool(getattr(account, "trade_allowed", False)),
                "trade_expert": bool(getattr(account, "trade_expert", False)),
            },
            "symbols": symbol_status,
            "active_symbols": [status["resolved"] for status in symbol_status.values() if status.get("entry_allowed")],
            "reasons": reasons,
        }

    def symbol_info_tick(self, symbol: str) -> Any:
        self.initialize()
        # Ensure symbol is visible in Market Watch before requesting tick
        resolved = self.resolve_symbol(symbol) or symbol
        mt5.symbol_select(resolved, True)
        tick = mt5.symbol_info_tick(resolved)
        if tick is None:
            raise MT5Error(f"Failed to get tick for {resolved}, error: {mt5.last_error()}")
        return tick

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start_pos: int = 0, count: int = 500) -> Any:
        self.initialize()
        resolved = self.resolve_symbol(symbol) or symbol
        rates = mt5.copy_rates_from_pos(resolved, timeframe, start_pos, count)
        if rates is None or len(rates) == 0:
            raise MT5Error(f"Failed to get rates for {resolved}, error: {mt5.last_error()}")
        return rates

    def account_info(self) -> Any:
        self.initialize()
        info = mt5.account_info()
        if info is None:
            raise MT5Error(f"Failed to get account info, error: {mt5.last_error()}")
        return info

    @staticmethod
    def _candidate_symbols(symbol: str) -> list[str]:
        candidates: list[str] = []
        seen: set[str] = set()
        for candidate in [symbol, *SYMBOL_ALIASES.get(symbol, [])]:
            normalized = candidate.strip()
            if not normalized:
                continue
            if normalized not in seen:
                candidates.append(normalized)
                seen.add(normalized)
        return candidates


@dataclass(slots=True)
class MT5MarketFeed:
    """Fetches live market data from MT5 and maintains windows."""
    
    client: MT5Client
    symbols: list[str] = field(default_factory=lambda: ["EURUSD", "XTIUSD", "XAUUSD", "BTCUSD"])
    regime_window_size: int = 72
    execution_window_size: int = 288
    regime_interval_minutes: int = 60
    execution_interval_minutes: int = 5
    _windows: dict[str, SymbolMarketWindow] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self):
        self.client.initialize()
        # Pre-select all symbols in MT5 MarketWatch
        if mt5:
            for symbol in self.symbols:
                info = mt5.symbol_info(symbol)
                if info is not None and not info.visible:
                    mt5.symbol_select(symbol, True)

    def fetch_all(self) -> dict[str, SymbolMarketWindow]:
        for symbol in self.symbols:
            try:
                self._fetch_symbol(symbol)
            except Exception as exc:
                logger.warning("failed to fetch MT5 data for %s: %s", symbol, exc)

        return {
            symbol: SymbolMarketWindow(
                regime=list(window.regime),
                execution=list(window.execution),
                order_book_imbalance=window.order_book_imbalance,
            )
            for symbol, window in self._windows.items()
            if len(window.regime) >= 8 and len(window.execution) >= 12
        }

    def _fetch_symbol(self, symbol: str) -> None:
        regime_timeframe = self._convert_timeframe(self.regime_interval_minutes)
        execution_timeframe = self._convert_timeframe(self.execution_interval_minutes)

        regime_rates = self.client.copy_rates_from_pos(symbol, regime_timeframe, 0, self.regime_window_size + 10)
        exec_rates = self.client.copy_rates_from_pos(symbol, execution_timeframe, 0, self.execution_window_size + 10)
        
        regime_snapshots = self._parse_rates(symbol, regime_rates, self.regime_interval_minutes)
        execution_snapshots = self._parse_rates(symbol, exec_rates, self.execution_interval_minutes)

        # Overlay live tick
        tick = self.client.symbol_info_tick(symbol)
        
        if regime_snapshots and execution_snapshots:
            regime_snapshots[-1] = self._apply_live_tick(regime_snapshots[-1], tick)
            execution_snapshots[-1] = self._apply_live_tick(execution_snapshots[-1], tick)

        self._windows[symbol] = SymbolMarketWindow(
            regime=regime_snapshots[-self.regime_window_size:],
            execution=execution_snapshots[-self.execution_window_size:],
            order_book_imbalance=0.0, # MT5 doesn't easily expose orderbook imbalance for standard symbols
        )

    def _convert_timeframe(self, minutes: int) -> int:
        if mt5 is None:
            return 0
        mapping = {
            1: mt5.TIMEFRAME_M1,
            5: mt5.TIMEFRAME_M5,
            15: mt5.TIMEFRAME_M15,
            30: mt5.TIMEFRAME_M30,
            60: mt5.TIMEFRAME_H1,
            240: mt5.TIMEFRAME_H4,
            1440: mt5.TIMEFRAME_D1,
        }
        return mapping.get(minutes, mt5.TIMEFRAME_H1)

    def _parse_rates(self, symbol: str, rates: Any, interval_minutes: int) -> list[MarketSnapshot]:
        snapshots = []
        for rate in rates:
            snapshots.append(MarketSnapshot(
                symbol=symbol,
                timestamp=self._normalize_epoch_timestamp(rate['time']),
                price=float(rate['close']),
                volume=float(rate['tick_volume']), # MT5 standard often uses tick volume
                bid=float(rate['close']),
                ask=float(rate['close']),
                source="mt5-ohlc",
                interval_minutes=interval_minutes,
                open=float(rate['open']),
                high=float(rate['high']),
                low=float(rate['low']),
            ))
        return snapshots

    def _apply_live_tick(self, snapshot: MarketSnapshot, tick: Any) -> MarketSnapshot:
        return MarketSnapshot(
            symbol=snapshot.symbol,
            timestamp=self._normalize_epoch_timestamp(tick.time) if tick.time > 0 else snapshot.timestamp,
            price=snapshot.price,
            volume=snapshot.volume,
            bid=float(tick.bid) if tick.bid > 0 else snapshot.bid,
            ask=float(tick.ask) if tick.ask > 0 else snapshot.ask,
            source="mt5-live",
            interval_minutes=snapshot.interval_minutes,
            open=snapshot.open,
            high=snapshot.high,
            low=snapshot.low,
        )

    @staticmethod
    def _normalize_epoch_timestamp(epoch_seconds: int | float, reference_now: datetime | None = None) -> datetime:
        observed = datetime.fromtimestamp(epoch_seconds, tz=UTC)
        reference = reference_now or datetime.now(UTC)
        delta_seconds = (observed - reference).total_seconds()
        if abs(delta_seconds) >= 1800:
            offset_hours = round(delta_seconds / 3600)
            if 0 < abs(offset_hours) <= 14:
                observed -= timedelta(hours=offset_hours)
        return observed

    def get_window(self, symbol: str) -> SymbolMarketWindow:
        return self._windows.get(symbol, SymbolMarketWindow())

    def get_all_windows(self) -> dict[str, SymbolMarketWindow]:
        return {
            symbol: SymbolMarketWindow(
                regime=list(window.regime),
                execution=list(window.execution),
                order_book_imbalance=window.order_book_imbalance,
            )
            for symbol, window in self._windows.items()
        }
