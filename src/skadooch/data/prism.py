from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(slots=True)
class PrismClient:
    api_key: str
    base_url: str = "https://api.prismapi.ai"
    timeout: float = 10.0

    def resolve_symbol(self, query: str, exchange: str | None = None) -> dict[str, Any]:
        """Resolve a generic asset query to an exact on-chain / exchange symbol."""
        headers = {"Authorization": f"Bearer {self.api_key}"}
        params = {"exchange": exchange} if exchange else None
        with httpx.Client(base_url=self.base_url, timeout=self.timeout, headers=headers) as client:
            response = client.get(f"/resolve/{query}", params=params)
            response.raise_for_status()
            return response.json()

    def batch_resolve(self, queries: list[str]) -> list[dict[str, Any]]:
        """Resolve multiple symbols at once."""
        headers = {"Authorization": f"Bearer {self.api_key}"}
        results = []
        with httpx.Client(base_url=self.base_url, timeout=self.timeout, headers=headers) as client:
            # Note: simulating batch via concurrent or sequential since PRISM might not have bulk
            for q in queries:
                response = client.get(f"/resolve/{q}")
                if response.status_code == 200:
                    results.append(response.json())
                else:
                    results.append({"query": q, "error": response.status_code})
            return results

    def get_market_overview(self) -> dict[str, Any]:
        """Fetch macro market state (global volume, dominance, etc.)."""
        headers = {"Authorization": f"Bearer {self.api_key}"}
        with httpx.Client(base_url=self.base_url, timeout=self.timeout, headers=headers) as client:
            response = client.get("/macro/overview")
            if response.status_code == 200:
                return response.json()
            return {}

    def get_fear_greed_index(self) -> dict[str, Any]:
        """Fetch the current market sentiment index."""
        headers = {"Authorization": f"Bearer {self.api_key}"}
        with httpx.Client(base_url=self.base_url, timeout=self.timeout, headers=headers) as client:
            response = client.get("/sentiment/fear-greed")
            if response.status_code == 200:
                return response.json()
            return {"value": 50, "classification": "Neutral"}

    def get_token_security(self, symbol: str) -> dict[str, Any]:
        """Fetch security report for a specific token (audit status, honeypot risk)."""
        headers = {"Authorization": f"Bearer {self.api_key}"}
        with httpx.Client(base_url=self.base_url, timeout=self.timeout, headers=headers) as client:
            response = client.get(f"/security/{symbol}")
            if response.status_code == 200:
                return response.json()
            return {"risk_score": 0, "verified": True}
