"""Live market data feed using Kraken CLI.

Polls Kraken for OHLC candles, ticker, and orderbook data, converting
everything into MarketSnapshot objects that the strategy engine consumes.
Maintains a rolling window of historical candles per symbol.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from skadooch.data.kraken import KrakenCliClient, KrakenCliError
from skadooch.schemas.models import MarketSnapshot

logger = logging.getLogger("skadooch.data.live_feed")


@dataclass(slots=True)
class LiveMarketFeed:
    """Fetches live market data from Kraken CLI and maintains rolling windows."""

    client: KrakenCliClient
    symbols: list[str] = field(default_factory=lambda: ["BTCUSD", "ETHUSD", "SOLUSD"])
    window_size: int = 48  # keep 48 candles of history
    interval_minutes: int = 60  # 1-hour candles
    _windows: dict[str, list[MarketSnapshot]] = field(default_factory=dict, init=False, repr=False)
    _orderbook_cache: dict[str, dict[str, Any]] = field(default_factory=dict, init=False, repr=False)

    def fetch_all(self) -> dict[str, list[MarketSnapshot]]:
        """Fetch latest data for all symbols. Returns the rolling window dict."""
        for symbol in self.symbols:
            try:
                self._fetch_symbol(symbol)
            except KrakenCliError as exc:
                logger.warning("failed to fetch %s: %s (category=%s)", symbol, exc, exc.category)
            except Exception as exc:
                logger.error("unexpected error fetching %s: %s", symbol, exc)
        return {symbol: list(self._windows[symbol]) for symbol in self.symbols if symbol in self._windows and len(self._windows[symbol]) >= 6}

    def _fetch_symbol(self, symbol: str) -> None:
        """Fetch OHLC and ticker data for a single symbol."""
        # Fetch OHLC candles
        ohlc_data = self.client.ohlc(symbol, interval=self.interval_minutes)
        snapshots = self._parse_ohlc(symbol, ohlc_data)

        if not snapshots:
            logger.warning("no OHLC data returned for %s", symbol)
            return

        # Fetch current ticker for live bid/ask
        ticker_data = self.client.ticker(symbol)
        bid, ask = self._parse_ticker(symbol, ticker_data)

        # Update the latest snapshot with live bid/ask
        if snapshots:
            snapshots[-1] = MarketSnapshot(
                symbol=snapshots[-1].symbol,
                timestamp=snapshots[-1].timestamp,
                price=snapshots[-1].price,
                volume=snapshots[-1].volume,
                bid=bid if bid > 0 else snapshots[-1].bid,
                ask=ask if ask > 0 else snapshots[-1].ask,
                source="kraken-live",
                interval_minutes=self.interval_minutes,
                open=snapshots[-1].open,
                high=snapshots[-1].high,
                low=snapshots[-1].low,
            )

        # Try to fetch orderbook for imbalance signals
        try:
            ob_data = self.client.orderbook(symbol, count=10)
            self._orderbook_cache[symbol] = ob_data
        except KrakenCliError:
            pass  # orderbook is optional enrichment

        # Store the rolling window (most recent `window_size` candles)
        self._windows[symbol] = snapshots[-self.window_size:]
        logger.info(
            "fetched %s: %d candles, last price=%.2f, bid=%.2f, ask=%.2f",
            symbol, len(self._windows[symbol]),
            snapshots[-1].price, snapshots[-1].bid, snapshots[-1].ask,
        )

    def _parse_ohlc(self, symbol: str, raw: dict[str, Any]) -> list[MarketSnapshot]:
        """Parse Kraken OHLC JSON into MarketSnapshot list."""
        snapshots: list[MarketSnapshot] = []

        # Kraken OHLC response format: {"XXBTZUSD": [[timestamp, open, high, low, close, vwap, volume, count], ...], "last": ...}
        # The key might be the Kraken internal pair name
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

                snapshots.append(MarketSnapshot(
                    symbol=symbol,
                    timestamp=timestamp,
                    price=close_price,
                    volume=volume,
                    bid=close_price,  # will be updated by ticker
                    ask=close_price,
                    source="kraken-ohlc",
                    interval_minutes=self.interval_minutes,
                    open=open_price,
                    high=high_price,
                    low=low_price,
                ))
            except (ValueError, IndexError) as exc:
                logger.debug("skipping malformed candle for %s: %s", symbol, exc)

        return snapshots

    def _parse_ticker(self, symbol: str, raw: dict[str, Any]) -> tuple[float, float]:
        """Parse Kraken ticker JSON and extract best bid/ask."""
        for key, value in raw.items():
            if isinstance(value, dict):
                try:
                    bid = float(value.get("b", [0])[0]) if isinstance(value.get("b"), list) else 0.0
                    ask = float(value.get("a", [0])[0]) if isinstance(value.get("a"), list) else 0.0
                    return bid, ask
                except (ValueError, IndexError):
                    pass
        return 0.0, 0.0

    def get_orderbook_imbalance(self, symbol: str) -> float:
        """Compute bid/ask volume imbalance from cached orderbook."""
        ob = self._orderbook_cache.get(symbol)
        if not ob:
            return 0.0

        for key, value in ob.items():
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

    def get_window(self, symbol: str) -> list[MarketSnapshot]:
        """Get the current rolling window for a symbol."""
        return list(self._windows.get(symbol, []))

    def get_all_windows(self) -> dict[str, list[MarketSnapshot]]:
        """Get all current rolling windows."""
        return {s: list(w) for s, w in self._windows.items() if len(w) >= 6}
