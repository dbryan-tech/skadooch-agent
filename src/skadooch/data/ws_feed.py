"""Kraken WebSocket v2 real-time ticker feed.

Provides sub-second price updates between OHLC polling cycles.
Thread-safe: runs a background thread that maintains the WebSocket
connection and updates a shared price cache.

Usage from scheduler::

    ws = KrakenWebSocketFeed(symbols=["BTC/USD", "ETH/USD"])
    ws.start()     # non-blocking, spawns daemon thread
    ...
    tick = ws.latest("BTC/USD")  # -> {"bid": ..., "ask": ..., "last": ..., "ts": ...}
    ws.stop()
"""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger("skadooch.data.ws_feed")

# Kraken WebSocket v2 endpoint (public, no auth)
_WS_URL = "wss://ws.kraken.com/v2"

# Map from OHLC-style symbol (e.g. "BTCUSD") to WS pair format (e.g. "BTC/USD")
_SYMBOL_MAP: dict[str, str] = {
    "BTCUSD": "BTC/USD",
    "ETHUSD": "ETH/USD",
    "SOLUSD": "SOL/USD",
    "XRPUSD": "XRP/USD",
    "AVAXUSD": "AVAX/USD",
    "DOTUSD": "DOT/USD",
    "LINKUSD": "LINK/USD",
    "MATICUSD": "MATIC/USD",
    "ADAUSD": "ADA/USD",
}

# Reverse map for lookup from WS pair back to OHLC symbol
_REVERSE_MAP: dict[str, str] = {v: k for k, v in _SYMBOL_MAP.items()}


def _to_ws_pair(symbol: str) -> str:
    """Convert 'BTCUSD' to 'BTC/USD' for the WebSocket API."""
    if symbol in _SYMBOL_MAP:
        return _SYMBOL_MAP[symbol]
    # Fallback: insert slash before last 3 chars
    if len(symbol) > 3 and "/" not in symbol:
        return f"{symbol[:-3]}/{symbol[-3:]}"
    return symbol


def _to_ohlc_symbol(ws_pair: str) -> str:
    """Convert 'BTC/USD' back to 'BTCUSD'."""
    if ws_pair in _REVERSE_MAP:
        return _REVERSE_MAP[ws_pair]
    return ws_pair.replace("/", "")


@dataclass
class TickerSnapshot:
    """Thread-safe container for a single symbol's latest tick data."""

    symbol: str
    bid: float = 0.0
    ask: float = 0.0
    last: float = 0.0
    volume_24h: float = 0.0
    high_24h: float = 0.0
    low_24h: float = 0.0
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class KrakenWebSocketFeed:
    """Non-blocking WebSocket feed for real-time Kraken ticker data.

    Uses a background daemon thread with automatic reconnection.
    Falls back gracefully if the ``websockets`` library is not installed.
    """

    def __init__(
        self,
        symbols: list[str] | None = None,
        reconnect_delay: float = 3.0,
        max_reconnect_delay: float = 60.0,
    ) -> None:
        self._ohlc_symbols = symbols or ["BTCUSD", "ETHUSD", "SOLUSD"]
        self._ws_pairs = [_to_ws_pair(s) for s in self._ohlc_symbols]
        self._reconnect_delay = reconnect_delay
        self._max_reconnect_delay = max_reconnect_delay

        self._cache: dict[str, TickerSnapshot] = {}
        self._lock = threading.Lock()
        self._running = False
        self._thread: threading.Thread | None = None
        self._connected = False
        self._connection_count = 0

    @property
    def connected(self) -> bool:
        return self._connected

    def start(self) -> None:
        """Start the WebSocket feed in a background daemon thread."""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="kraken-ws-feed")
        self._thread.start()
        logger.info("WebSocket feed started for %s", ", ".join(self._ohlc_symbols))

    def stop(self) -> None:
        """Signal the feed to stop. The daemon thread will exit."""
        self._running = False
        self._connected = False
        logger.info("WebSocket feed stop requested")

    def latest(self, ohlc_symbol: str) -> TickerSnapshot | None:
        """Get the latest tick for a symbol (thread-safe)."""
        with self._lock:
            return self._cache.get(ohlc_symbol)

    def latest_all(self) -> dict[str, TickerSnapshot]:
        """Get the latest ticks for all symbols (thread-safe)."""
        with self._lock:
            return dict(self._cache)

    def update_live_quote(self, ohlc_symbol: str, bid: float, ask: float) -> tuple[float, float]:
        """If we have a fresher WS tick, return that instead. Otherwise pass-through."""
        tick = self.latest(ohlc_symbol)
        if tick is None:
            return bid, ask
        # Only use WS data if it's fresh (< 30 seconds old)
        age = (datetime.now(UTC) - tick.updated_at).total_seconds()
        if age > 30.0:
            return bid, ask
        return (tick.bid if tick.bid > 0 else bid, tick.ask if tick.ask > 0 else ask)

    # --- Internal WebSocket loop ---

    def _run_loop(self) -> None:
        """Main reconnection loop. Tries websockets library, falls back to httpx polling."""
        delay = self._reconnect_delay
        while self._running:
            try:
                self._run_ws_connection()
            except ImportError:
                logger.warning(
                    "websockets library not installed — falling back to REST ticker polling. "
                    "Install with: pip install websockets"
                )
                self._run_rest_fallback()
                return
            except Exception as exc:
                self._connected = False
                if not self._running:
                    return
                logger.warning("WebSocket disconnected: %s — reconnecting in %.1fs", exc, delay)
                time.sleep(delay)
                delay = min(delay * 1.5 + random.uniform(0, 2.0), self._max_reconnect_delay)

    def _run_ws_connection(self) -> None:
        """Connect to Kraken WS v2 and process ticker messages."""
        import websockets.sync.client as ws_client  # type: ignore[import-untyped]

        with ws_client.connect(_WS_URL, additional_headers={"User-Agent": "Skadooch/2.0"}) as ws:
            self._connected = True
            self._connection_count += 1
            logger.info("WebSocket connected to %s (connection #%d)", _WS_URL, self._connection_count)

            # Subscribe to ticker channel
            subscribe_msg = {
                "method": "subscribe",
                "params": {
                    "channel": "ticker",
                    "symbol": self._ws_pairs,
                },
            }
            ws.send(json.dumps(subscribe_msg))
            logger.info("Subscribed to ticker for %s", ", ".join(self._ws_pairs))

            while self._running:
                try:
                    raw = ws.recv(timeout=10.0)
                except TimeoutError:
                    # Send a ping to keep the connection alive
                    try:
                        ws.ping()
                    except Exception:
                        break
                    continue

                if not raw:
                    continue

                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                self._process_message(msg)

    def _process_message(self, msg: dict[str, Any]) -> None:
        """Parse a Kraken WS v2 ticker message and update the cache."""
        # Kraken WS v2 format: {"channel": "ticker", "type": "update", "data": [...]}
        channel = msg.get("channel")
        if channel != "ticker":
            return

        data_list = msg.get("data", [])
        if not isinstance(data_list, list):
            return

        now = datetime.now(UTC)
        for data in data_list:
            if not isinstance(data, dict):
                continue
            ws_pair = data.get("symbol", "")
            ohlc_symbol = _to_ohlc_symbol(ws_pair)

            try:
                bid = float(data.get("bid", 0.0))
                ask = float(data.get("ask", 0.0))
                last = float(data.get("last", 0.0))
                volume = float(data.get("volume", 0.0))
                high = float(data.get("high", 0.0))
                low = float(data.get("low", 0.0))
            except (TypeError, ValueError):
                continue

            tick = TickerSnapshot(
                symbol=ohlc_symbol,
                bid=bid,
                ask=ask,
                last=last,
                volume_24h=volume,
                high_24h=high,
                low_24h=low,
                updated_at=now,
            )

            with self._lock:
                self._cache[ohlc_symbol] = tick

    def _run_rest_fallback(self) -> None:
        """Fallback: poll REST ticker every 2 seconds when websockets unavailable."""
        import httpx

        logger.info("REST ticker polling fallback active for %s", ", ".join(self._ohlc_symbols))
        while self._running:
            try:
                pairs = ",".join(self._ohlc_symbols)
                resp = httpx.get(
                    f"https://api.kraken.com/0/public/Ticker?pair={pairs}",
                    timeout=10.0,
                )
                resp.raise_for_status()
                payload = resp.json()
                result = payload.get("result", {})
                now = datetime.now(UTC)

                for key, data in result.items():
                    # Kraken returns keys like "XXBTZUSD" — try to match
                    ohlc_symbol = self._match_ohlc_symbol(key)
                    if not ohlc_symbol:
                        continue

                    bid = float(data.get("b", [0])[0]) if isinstance(data.get("b"), list) else 0.0
                    ask = float(data.get("a", [0])[0]) if isinstance(data.get("a"), list) else 0.0
                    last = float(data.get("c", [0])[0]) if isinstance(data.get("c"), list) else 0.0
                    vol = float(data.get("v", [0, 0])[1]) if isinstance(data.get("v"), list) else 0.0
                    high = float(data.get("h", [0, 0])[1]) if isinstance(data.get("h"), list) else 0.0
                    low = float(data.get("l", [0, 0])[1]) if isinstance(data.get("l"), list) else 0.0

                    tick = TickerSnapshot(
                        symbol=ohlc_symbol,
                        bid=bid,
                        ask=ask,
                        last=last,
                        volume_24h=vol,
                        high_24h=high,
                        low_24h=low,
                        updated_at=now,
                    )
                    with self._lock:
                        self._cache[ohlc_symbol] = tick

                self._connected = True
            except Exception as exc:
                self._connected = False
                logger.warning("REST ticker poll failed: %s", exc)

            # Poll every 2 seconds
            for _ in range(4):
                if not self._running:
                    return
                time.sleep(0.5)

    def _match_ohlc_symbol(self, kraken_key: str) -> str | None:
        """Try to match a Kraken result key (e.g. 'XXBTZUSD') to our OHLC symbol."""
        # Direct match
        if kraken_key in self._ohlc_symbols:
            return kraken_key
        # Strip X/Z prefixes
        normalized = kraken_key.lstrip("XZ")
        if normalized in self._ohlc_symbols:
            return normalized
        # XBT -> BTC
        for ohlc in self._ohlc_symbols:
            if ohlc.replace("BTC", "XBT") in kraken_key or ohlc in kraken_key:
                return ohlc
        return None
