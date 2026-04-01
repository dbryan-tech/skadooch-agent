"""Live dual-timeframe market data feed using Kraken CLI + WebSocket overlay."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from skadooch.data.kraken import KrakenCliClient, KrakenCliError
from skadooch.data.ws_feed import KrakenWebSocketFeed
from skadooch.schemas.models import MarketSnapshot, SymbolMarketWindow

logger = logging.getLogger("skadooch.data.live_feed")


@dataclass(slots=True)
class LiveMarketFeed:
    """Fetches live market data and maintains 1h regime + 5m execution windows.

    When a ``ws_feed`` is provided, real-time WebSocket tick data is overlaid
    onto the latest OHLC snapshots for sub-second quote freshness.
    """

    client: KrakenCliClient
    symbols: list[str] = field(default_factory=lambda: ["BTCUSD", "ETHUSD", "SOLUSD"])
    regime_window_size: int = 72
    execution_window_size: int = 288
    regime_interval_minutes: int = 60
    execution_interval_minutes: int = 5
    ws_feed: KrakenWebSocketFeed | None = None
    _windows: dict[str, SymbolMarketWindow] = field(default_factory=dict, init=False, repr=False)
    _orderbook_cache: dict[str, dict[str, Any]] = field(default_factory=dict, init=False, repr=False)

    def fetch_all(self) -> dict[str, SymbolMarketWindow]:
        for symbol in self.symbols:
            try:
                self._fetch_symbol(symbol)
            except KrakenCliError as exc:
                logger.warning("failed to fetch %s: %s (category=%s)", symbol, exc, exc.category)
            except Exception as exc:
                logger.error("unexpected error fetching %s: %s", symbol, exc)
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
        regime_snapshots = self._parse_ohlc(symbol, self.client.ohlc(symbol, interval=self.regime_interval_minutes), self.regime_interval_minutes)
        execution_snapshots = self._parse_ohlc(symbol, self.client.ohlc(symbol, interval=self.execution_interval_minutes), self.execution_interval_minutes)
        if not regime_snapshots or not execution_snapshots:
            logger.warning("no OHLC data returned for %s", symbol)
            return

        ticker_data = self.client.ticker(symbol)
        bid, ask = self._parse_ticker(ticker_data)
        # Overlay WebSocket tick if available and fresher
        if self.ws_feed is not None:
            bid, ask = self.ws_feed.update_live_quote(symbol, bid, ask)
        regime_snapshots[-1] = self._apply_live_quote(regime_snapshots[-1], bid, ask)
        execution_snapshots[-1] = self._apply_live_quote(execution_snapshots[-1], bid, ask)

        order_book_imbalance = 0.0
        try:
            ob_data = self.client.orderbook(symbol, count=10)
            self._orderbook_cache[symbol] = ob_data
            order_book_imbalance = self.get_orderbook_imbalance(symbol)
        except KrakenCliError:
            pass

        self._windows[symbol] = SymbolMarketWindow(
            regime=regime_snapshots[-self.regime_window_size :],
            execution=execution_snapshots[-self.execution_window_size :],
            order_book_imbalance=order_book_imbalance,
        )
        logger.info(
            "fetched %s: regime=%d execution=%d last=%.2f bid=%.2f ask=%.2f",
            symbol,
            len(self._windows[symbol].regime),
            len(self._windows[symbol].execution),
            execution_snapshots[-1].price,
            execution_snapshots[-1].bid,
            execution_snapshots[-1].ask,
        )

    def _parse_ohlc(self, symbol: str, raw: dict[str, Any], interval_minutes: int) -> list[MarketSnapshot]:
        snapshots: list[MarketSnapshot] = []
        ohlc_array = None
        for key, value in raw.items():
            if key == "last":
                continue
            if isinstance(value, list):
                ohlc_array = value
                break
        if not ohlc_array:
            return []

        for candle in ohlc_array:
            if not isinstance(candle, list) or len(candle) < 7:
                continue
            try:
                timestamp = datetime.fromtimestamp(float(candle[0]), tz=UTC)
                open_price = float(candle[1])
                high_price = float(candle[2])
                low_price = float(candle[3])
                close_price = float(candle[4])
                volume = float(candle[6])
                snapshots.append(
                    MarketSnapshot(
                        symbol=symbol,
                        timestamp=timestamp,
                        price=close_price,
                        volume=volume,
                        bid=close_price,
                        ask=close_price,
                        source="kraken-ohlc",
                        interval_minutes=interval_minutes,
                        open=open_price,
                        high=high_price,
                        low=low_price,
                    )
                )
            except (ValueError, IndexError):
                continue
        return snapshots

    @staticmethod
    def _parse_ticker(raw: dict[str, Any]) -> tuple[float, float]:
        for value in raw.values():
            if isinstance(value, dict):
                try:
                    bid = float(value.get("b", [0])[0]) if isinstance(value.get("b"), list) else 0.0
                    ask = float(value.get("a", [0])[0]) if isinstance(value.get("a"), list) else 0.0
                    return bid, ask
                except (ValueError, IndexError):
                    return 0.0, 0.0
        return 0.0, 0.0

    @staticmethod
    def _apply_live_quote(snapshot: MarketSnapshot, bid: float, ask: float) -> MarketSnapshot:
        return MarketSnapshot(
            symbol=snapshot.symbol,
            timestamp=snapshot.timestamp,
            price=snapshot.price,
            volume=snapshot.volume,
            bid=bid if bid > 0 else snapshot.bid,
            ask=ask if ask > 0 else snapshot.ask,
            source="kraken-live",
            interval_minutes=snapshot.interval_minutes,
            open=snapshot.open,
            high=snapshot.high,
            low=snapshot.low,
        )

    def get_orderbook_imbalance(self, symbol: str) -> float:
        ob = self._orderbook_cache.get(symbol)
        if not ob:
            return 0.0

        for value in ob.values():
            if isinstance(value, dict):
                bids = value.get("bids", [])
                asks = value.get("asks", [])
                if not bids or not asks:
                    return 0.0
                try:
                    bid_vol = sum(float(b[1]) for b in bids if len(b) >= 2)
                    ask_vol = sum(float(a[1]) for a in asks if len(a) >= 2)
                    total = bid_vol + ask_vol
                    if total == 0:
                        return 0.0
                    return round((bid_vol - ask_vol) / total, 4)
                except (ValueError, IndexError):
                    return 0.0
        return 0.0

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
