"""Kraken CLI client wrapper.

Provides structured access to market data, paper trading, and live trading
via the Kraken CLI binary.  Handles WSL routing, JSON parsing, error
classification, and automatic retries for transient failures.
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger("skadooch.data.kraken")


class KrakenCliError(RuntimeError):
    """Raised when the Kraken CLI returns a non-zero exit code."""

    def __init__(self, message: str, category: str = "unknown", retryable: bool = False) -> None:
        super().__init__(message)
        self.category = category
        self.retryable = retryable


@dataclass(slots=True)
class KrakenCliClient:
    command: str = "kraken"
    wsl_distro: str | None = None
    max_retries: int = 3
    retry_delay: float = 2.0
    timeout: int = 30

    # --- Circuit Breaker ---
    _cb_failure_count: int = 0
    _cb_trip_threshold: int = 5
    _cb_cooldown_seconds: float = 60.0
    _cb_tripped_at: float = 0.0  # monotonic timestamp
    _cb_state: str = "closed"  # closed | open | half-open

    def __post_init__(self) -> None:
        object.__setattr__(self, "_cb_failure_count", 0)
        object.__setattr__(self, "_cb_tripped_at", 0.0)
        object.__setattr__(self, "_cb_state", "closed")

    def _cb_check(self) -> None:
        """Check circuit breaker state before executing a command."""
        if self._cb_state == "open":
            elapsed = time.monotonic() - self._cb_tripped_at
            if elapsed < self._cb_cooldown_seconds:
                remaining = round(self._cb_cooldown_seconds - elapsed, 1)
                raise KrakenCliError(
                    f"Circuit breaker OPEN — CLI unavailable for {remaining}s more",
                    category="circuit_breaker",
                    retryable=True,
                )
            # Transition to half-open: allow one probe request
            object.__setattr__(self, "_cb_state", "half-open")
            logger.info("Circuit breaker transitioning to HALF-OPEN (probing)")

    def _cb_on_success(self) -> None:
        """Reset circuit breaker on successful command."""
        if self._cb_failure_count > 0 or self._cb_state != "closed":
            if self._cb_state == "half-open":
                logger.info("Circuit breaker CLOSED — CLI recovered after %d failures", self._cb_failure_count)
            object.__setattr__(self, "_cb_failure_count", 0)
            object.__setattr__(self, "_cb_state", "closed")

    def _cb_on_failure(self) -> None:
        """Record failure and trip circuit breaker if threshold exceeded."""
        count = self._cb_failure_count + 1
        object.__setattr__(self, "_cb_failure_count", count)
        if self._cb_state == "half-open":
            # Probe failed — reopen the circuit
            object.__setattr__(self, "_cb_state", "open")
            object.__setattr__(self, "_cb_tripped_at", time.monotonic())
            logger.warning("Circuit breaker re-OPENED — probe failed (total failures: %d)", count)
        elif count >= self._cb_trip_threshold:
            object.__setattr__(self, "_cb_state", "open")
            object.__setattr__(self, "_cb_tripped_at", time.monotonic())
            logger.error(
                "Circuit breaker TRIPPED — %d consecutive CLI failures. "
                "Pausing for %.0fs before retry.",
                count, self._cb_cooldown_seconds,
            )

    def run(self, args: list[str], retries: int | None = None) -> dict[str, Any]:
        """Execute a Kraken CLI command and return parsed JSON."""
        self._cb_check()
        command = self._build_command(args)
        max_attempts = retries if retries is not None else self.max_retries

        for attempt in range(max_attempts):
            try:
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    check=False,
                )
                if not result.stdout.strip():
                    if result.returncode != 0:
                        stderr = result.stderr.strip()
                        raise KrakenCliError(
                            (
                                f"kraken CLI returned exit code {result.returncode} with no output"
                                + (f": {stderr}" if stderr else "")
                            ),
                            category="io",
                        )
                    return {}

                payload = json.loads(result.stdout)
                if result.returncode != 0:
                    category = payload.get("error", "api")
                    retryable = payload.get("retryable", False)
                    message = payload.get("message", "kraken CLI call failed")
                    if category == "rate_limit" and attempt < max_attempts - 1:
                        wait = self.retry_delay * (2 ** attempt)
                        logger.warning("rate limited, retrying in %.1fs (attempt %d/%d)", wait, attempt + 1, max_attempts)
                        time.sleep(wait)
                        continue
                    raise KrakenCliError(message, category=category, retryable=retryable)
                self._cb_on_success()
                return payload

            except subprocess.TimeoutExpired:
                if attempt < max_attempts - 1:
                    logger.warning("timeout, retrying (attempt %d/%d)", attempt + 1, max_attempts)
                    time.sleep(self.retry_delay)
                    continue
                raise KrakenCliError("kraken CLI timed out", category="network", retryable=True)
            except json.JSONDecodeError as exc:
                self._cb_on_failure()
                raise KrakenCliError(f"invalid JSON from kraken CLI: {exc}", category="parse") from exc
            except FileNotFoundError as exc:
                self._cb_on_failure()
                raise KrakenCliError(f"kraken CLI command not found: {command[0]}", category="io") from exc

        self._cb_on_failure()
        raise KrakenCliError("max retries exceeded", category="network", retryable=True)

    # --- Market Data (Public, no API keys needed) ---

    def status(self) -> dict[str, Any]:
        try:
            return self.run(["status", "-o", "json"])
        except KrakenCliError as exc:
            if self._should_fallback_public(exc):
                return self._public_request("SystemStatus").get("result", {})
            raise

    def ticker(self, symbol: str) -> dict[str, Any]:
        try:
            return self.run(["ticker", symbol, "-o", "json"])
        except KrakenCliError as exc:
            if self._should_fallback_public(exc):
                return self._public_request("Ticker", {"pair": symbol}).get("result", {})
            raise

    def multi_ticker(self, symbols: list[str]) -> dict[str, Any]:
        return self.run(["ticker", *symbols, "-o", "json"])

    def ohlc(self, symbol: str, interval: int = 60) -> dict[str, Any]:
        try:
            return self.run(["ohlc", symbol, "--interval", str(interval), "-o", "json"])
        except KrakenCliError as exc:
            if self._should_fallback_public(exc):
                return self._public_request("OHLC", {"pair": symbol, "interval": interval}).get("result", {})
            raise

    def orderbook(self, symbol: str, count: int = 25) -> dict[str, Any]:
        try:
            return self.run(["orderbook", symbol, "--count", str(count), "-o", "json"])
        except KrakenCliError as exc:
            if self._should_fallback_public(exc):
                return self._public_request("Depth", {"pair": symbol, "count": count}).get("result", {})
            raise

    def recent_trades(self, symbol: str, count: int = 100) -> dict[str, Any]:
        try:
            return self.run(["trades", symbol, "--count", str(count), "-o", "json"])
        except KrakenCliError as exc:
            if self._should_fallback_public(exc):
                return self._public_request("Trades", {"pair": symbol, "count": count}).get("result", {})
            raise

    # --- Account Data (Private, needs API keys) ---

    def balance(self) -> dict[str, Any]:
        return self.run(["balance", "-o", "json"])

    def extended_balance(self) -> dict[str, Any]:
        return self.run(["extended-balance", "-o", "json"])

    def open_orders(self) -> dict[str, Any]:
        return self.run(["open-orders", "-o", "json"])

    def trades_history(self) -> dict[str, Any]:
        return self.run(["trades-history", "-o", "json"])

    # --- Trading (Private, needs API keys with trade permissions) ---

    def order_buy(
        self,
        symbol: str,
        volume: float,
        order_type: str = "market",
        price: float | None = None,
    ) -> dict[str, Any]:
        args = ["order", "buy", symbol, str(volume)]
        if order_type == "limit" and price is not None:
            args.extend(["--type", "limit", "--price", str(price)])
        args.extend(["-o", "json"])
        return self.run(args)

    def order_sell(
        self,
        symbol: str,
        volume: float,
        order_type: str = "market",
        price: float | None = None,
    ) -> dict[str, Any]:
        args = ["order", "sell", symbol, str(volume)]
        if order_type == "limit" and price is not None:
            args.extend(["--type", "limit", "--price", str(price)])
        args.extend(["-o", "json"])
        return self.run(args)

    def cancel_order(self, txid: str) -> dict[str, Any]:
        return self.run(["order", "cancel", txid, "-o", "json"])

    def cancel_after(self, seconds: int = 120) -> dict[str, Any]:
        """Dead man's switch — cancels all orders if not reset within N seconds."""
        return self.run(["order", "cancel-after", str(seconds), "-o", "json"])

    # --- Paper Trading (No API keys needed) ---

    def paper_init(self, balance: float = 10_000, currency: str = "USD") -> dict[str, Any]:
        return self.run(["paper", "init", "--balance", str(balance), "--currency", currency, "-o", "json"])

    def paper_buy(
        self,
        symbol: str,
        volume: float,
        order_type: str = "market",
        price: float | None = None,
    ) -> dict[str, Any]:
        args = ["paper", "buy", symbol, str(volume)]
        if order_type == "limit" and price is not None:
            args.extend(["--type", "limit", "--price", str(price)])
        args.extend(["-o", "json"])
        return self.run(args)

    def paper_sell(
        self,
        symbol: str,
        volume: float,
        order_type: str = "market",
        price: float | None = None,
    ) -> dict[str, Any]:
        args = ["paper", "sell", symbol, str(volume)]
        if order_type == "limit" and price is not None:
            args.extend(["--type", "limit", "--price", str(price)])
        args.extend(["-o", "json"])
        return self.run(args)

    def paper_status(self) -> dict[str, Any]:
        return self.run(["paper", "status", "-o", "json"])

    def paper_balance(self) -> dict[str, Any]:
        return self.run(["paper", "balance", "-o", "json"])

    def paper_orders(self) -> dict[str, Any]:
        return self.run(["paper", "orders", "-o", "json"])

    def paper_history(self) -> dict[str, Any]:
        return self.run(["paper", "history", "-o", "json"])

    def paper_cancel(self, order_id: str) -> dict[str, Any]:
        return self.run(["paper", "cancel", order_id, "-o", "json"])

    def paper_cancel_all(self) -> dict[str, Any]:
        return self.run(["paper", "cancel-all", "-o", "json"])

    def paper_reset(self) -> dict[str, Any]:
        return self.run(["paper", "reset", "-o", "json"])

    # --- Internal ---

    def _build_command(self, args: list[str]) -> list[str]:
        if self.wsl_distro:
            return ["wsl", "-d", self.wsl_distro, "--", self.command, *args]
        return [self.command, *args]

    def _public_request(self, endpoint: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        response = httpx.get(
            f"https://api.kraken.com/0/public/{endpoint}",
            params=params,
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()
        errors = payload.get("error", [])
        if errors:
            raise KrakenCliError(
                f"kraken public API error: {errors}",
                category="api",
            )
        return payload

    @staticmethod
    def _should_fallback_public(exc: KrakenCliError) -> bool:
        message = str(exc).lower()
        return exc.category in {"io", "network", "parse"} or "access is denied" in message or "not found" in message
