from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger("skadooch.reporting.social")


@dataclass(slots=True)
class SocialClient:
    """Client for posting automated trading updates to 'social' platforms."""
    # Note: For the hackathon, we simulate or use a specific webhook/API for social engagement score.
    # We will simulate the X/Twitter posting via a webhook if real API keys aren't provided.
    api_key: str | None = None
    webhook_url: str | None = None
    
    def post_daily_update(self, agent_name: str, pnl: float, draw_down: float, trades: int, image_url: str | None = None) -> bool:
        """Post the daily PnL and agent stats to social media."""
        status = "🟢 PROFITABLE" if pnl >= 0 else "🔴 DRAWDOWN"
        text = (
            f"🤖 {agent_name} Daily Sitrep\n\n"
            f"Status: {status}\n"
            f"Net PnL: ${pnl:.2f}\n"
            f"Executions: {trades} trades\n"
            f"Max Drawdown: {draw_down * 100:.2f}%\n\n"
            f"Building in public for the @lablabai AI Trading Agents hackathon. "
            f"Powered by @krakenfx CLI and @Surgexyz_\n"
            f"#AITradingAgents #KrakenAPI #Base"
        )
        
        logger.info("Generated Social Post:\n%s", text)
        
        if self.webhook_url:
            try:
                payload: dict[str, Any] = {"content": text}
                if image_url:
                    payload["embeds"] = [{"image": {"url": image_url}}]
                response = httpx.post(self.webhook_url, json=payload, timeout=10.0)
                if response.status_code in (200, 204):
                    logger.info("Successfully broadcasted social update.")
                    return True
                else:
                    logger.warning("Failed to broadcast social update: %s", response.text)
            except Exception as exc:
                logger.error("Error broadcasting social update: %s", exc)
                return False
                
        return True
