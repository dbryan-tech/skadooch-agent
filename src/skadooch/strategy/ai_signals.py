"""AI-powered signal quality filter using OpenRouter free models.

Provides a "second opinion" on technical signals by querying a free LLM
with structured market context. Only trades that pass BOTH the technical
analysis engine AND the AI filter are executed.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

logger = logging.getLogger("skadooch.strategy.ai_signals")

# Rotate through free models for redundancy + rate limit avoidance
_FREE_MODELS = [
    "qwen/qwen3-235b-a22b:free",
    "google/gemma-3-27b-it:free",
    "mistralai/mistral-small-3.1-24b-instruct:free",
    "nvidia/llama-3.1-nemotron-70b-instruct:free",
    "deepseek/deepseek-r1-0528:free",
    "meta-llama/llama-4-maverick:free",
]


@dataclass(slots=True)
class AISignalResult:
    """Result from AI signal analysis for a single symbol."""
    symbol: str
    direction: str  # "long", "short", "skip"
    confidence: float  # 0.0 - 1.0
    reasoning: str
    ai_agrees_with_technical: bool
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(slots=True)
class AISignalCache:
    """Cache for AI signal results to avoid excessive API calls."""
    results: dict[str, AISignalResult] = field(default_factory=dict)
    last_refresh: float = 0.0
    refresh_interval_seconds: float = 120.0  # refresh every 2 minutes


class AISignalEngine:
    """Queries OpenRouter free LLMs for market analysis overlay."""

    def __init__(
        self,
        api_key: str,
        refresh_interval_seconds: float = 120.0,
        timeout: float = 30.0,
    ) -> None:
        self.api_key = api_key
        self.base_url = "https://openrouter.ai/api/v1/chat/completions"
        self.timeout = timeout
        self._cache = AISignalCache(refresh_interval_seconds=refresh_interval_seconds)
        self._model_index = 0
        self._consecutive_failures = 0

    def _next_model(self) -> str:
        """Rotate through free models."""
        model = _FREE_MODELS[self._model_index % len(_FREE_MODELS)]
        self._model_index += 1
        return model

    def _build_prompt(self, market_context: dict[str, Any], news_data: dict[str, list[dict[str, str]]] | None = None) -> str:
        """Build structured prompt for the AI model."""
        symbols_data = []
        for symbol, data in market_context.items():
            symbols_data.append(
                f"**{symbol}**:\n"
                f"  Price: ${data.get('price', 0):.2f}\n"
                f"  RSI(14): {data.get('rsi', 50):.1f}\n"
                f"  MACD Histogram: {data.get('macd_histogram', 0):.4f}\n"
                f"  ADX: {data.get('adx', 0):.1f}\n"
                f"  BB Position: {data.get('bb_position', 0.5):.2f} (0=lower band, 1=upper band)\n"
                f"  Heikin Ashi Bias: {data.get('heikin_ashi_bias', 0):.4f}\n"
                f"  Volume Surge: {data.get('volume_surge', False)}\n"
                f"  Order Book Imbalance: {data.get('order_book_imbalance', 0):.4f}\n"
                f"  Trend Quality: {data.get('trend_quality', 0):.2f}\n"
                f"  ATR%: {data.get('atr_pct', 0):.4f}\n"
                f"  Regime: {data.get('regime', 'unknown')}\n"
                f"  Entry Trigger: {data.get('entry_trigger', 'none')}\n"
                f"  Technical Signal: {data.get('technical_action', 'hold')}\n"
                f"  Technical Score: {data.get('technical_score', 0):.3f}\n"
            )
            
            if news_data and symbol in news_data:
                symbols_data.append(f"  Recent News for {symbol}:")
                for item in news_data[symbol]:
                    symbols_data.append(f"   - {item.get('title', '')}")

        symbols_text = "\n".join(symbols_data)

        return f"""You are an expert crypto trading analyst. Analyze these crypto markets and decide which trades to take.

CRITICAL RULES:
1. You must ONLY recommend trades with VERY HIGH probability of immediate profit (within 5-30 minutes)
2. Say "skip" if there is ANY doubt - preserving capital is more important than capturing every move
3. For "long": price must be poised to go UP with strong momentum + volume confirmation
4. For "short": price must be poised to go DOWN with bearish momentum + volume confirmation
5. Never recommend trading against the dominant trend

CURRENT MARKET STATE:
{symbols_text}

Fear & Greed Index: {market_context.get('_fear_greed', 50)}
Market Sentiment: {market_context.get('_sentiment_trend', 'neutral')}

Respond with ONLY a valid JSON object (no markdown, no explanation outside JSON):
{{
  "signals": [
    {{"symbol": "BTCUSD", "direction": "long|short|skip", "confidence": 0.0-1.0, "reasoning": "brief reason"}},
    ...one entry per symbol...
  ]
}}"""

    def evaluate(
        self,
        market_context: dict[str, Any],
        news_data: dict[str, list[dict[str, str]]] | None = None,
    ) -> dict[str, AISignalResult]:
        """Query AI model for signal quality assessment.

        Returns cached results if within refresh interval.
        """
        now = time.monotonic()
        if (
            self._cache.results
            and now - self._cache.last_refresh < self._cache.refresh_interval_seconds
        ):
            return self._cache.results

        try:
            results = self._query_model(market_context, news_data)
            self._cache.results = results
            self._cache.last_refresh = now
            self._consecutive_failures = 0
            return results
        except Exception as exc:
            self._consecutive_failures += 1
            logger.warning(
                "AI signal query failed (attempt %d): %s",
                self._consecutive_failures,
                exc,
            )
            # Return cached results on failure, or empty dict
            return self._cache.results

    def _query_model(self, market_context: dict[str, Any], news_data: dict[str, list[dict[str, str]]] | None) -> dict[str, AISignalResult]:
        """Send request to OpenRouter API."""
        model = self._next_model()
        prompt = self._build_prompt(market_context, news_data)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://skadooch-trading-agent.ai",
            "X-Title": "Skadooch Trading Agent",
        }

        payload = {
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": "You are a crypto trading signal analyst. Respond ONLY with valid JSON. No markdown formatting.",
                },
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.1,  # Low temp for consistent analysis
            "max_tokens": 1024,
        }

        logger.info("AI signal query using model: %s", model)

        with httpx.Client(timeout=self.timeout) as client:
            response = client.post(self.base_url, headers=headers, json=payload)
            response.raise_for_status()

        data = response.json()
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "")

        return self._parse_response(content, market_context)

    def _parse_response(
        self, content: str, market_context: dict[str, Any]
    ) -> dict[str, AISignalResult]:
        """Parse AI model response into structured signals."""
        results: dict[str, AISignalResult] = {}

        # Clean up response - strip markdown code blocks if present
        cleaned = content.strip()
        if cleaned.startswith("```"):
            lines = cleaned.split("\n")
            # Remove first and last code fence lines
            lines = [l for l in lines if not l.strip().startswith("```")]
            cleaned = "\n".join(lines)

        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            # Try to extract JSON from within the text
            start = cleaned.find("{")
            end = cleaned.rfind("}") + 1
            if start >= 0 and end > start:
                try:
                    parsed = json.loads(cleaned[start:end])
                except json.JSONDecodeError:
                    logger.warning("Failed to parse AI response: %s", content[:200])
                    return results
            else:
                logger.warning("No JSON found in AI response: %s", content[:200])
                return results

        signals = parsed.get("signals", [])
        for sig in signals:
            symbol = sig.get("symbol", "")
            if not symbol or symbol.startswith("_"):
                continue

            direction = sig.get("direction", "skip").lower()
            confidence = float(sig.get("confidence", 0.0))
            reasoning = sig.get("reasoning", "")

            # Check if AI agrees with technical signal
            tech_action = market_context.get(symbol, {}).get("technical_action", "hold")
            ai_agrees = False
            if direction == "long" and tech_action == "buy":
                ai_agrees = True
            elif direction == "short" and tech_action == "sell":
                ai_agrees = True
            elif direction == "skip":
                ai_agrees = tech_action == "hold"

            results[symbol] = AISignalResult(
                symbol=symbol,
                direction=direction,
                confidence=confidence,
                reasoning=reasoning,
                ai_agrees_with_technical=ai_agrees,
            )

        logger.info(
            "AI signals: %s",
            {s: f"{r.direction}({r.confidence:.2f})" for s, r in results.items()},
        )
        return results

    def should_trade(
        self,
        symbol: str,
        technical_action: str,
        technical_score: float,
    ) -> tuple[bool, float, str]:
        """Check if AI agrees with the technical signal.

        Returns (should_trade, adjusted_score, reason).

        If AI data is unavailable, defaults to allowing the trade
        (graceful degradation).
        """
        if not self._cache.results:
            return True, technical_score, "AI cache empty — technical signal only"

        ai_result = self._cache.results.get(symbol)
        if ai_result is None:
            return True, technical_score, "no AI signal for symbol"

        # If AI agrees with technical → boost confidence
        if ai_result.ai_agrees_with_technical and ai_result.confidence >= 0.6:
            boosted = min(technical_score * 1.15, 0.98)
            return True, boosted, f"AI confirms ({ai_result.confidence:.2f}): {ai_result.reasoning}"

        # If AI says skip with high confidence → block the trade
        if ai_result.direction == "skip" and ai_result.confidence >= 0.7:
            return False, technical_score * 0.5, f"AI blocks ({ai_result.confidence:.2f}): {ai_result.reasoning}"

        # If AI disagrees with direction → reduce score
        if not ai_result.ai_agrees_with_technical and ai_result.confidence >= 0.6:
            reduced = technical_score * 0.7
            return reduced >= 0.45, reduced, f"AI disagrees ({ai_result.confidence:.2f}): {ai_result.reasoning}"

        # Low AI confidence → defer to technical
        return True, technical_score, "AI uncertain — deferring to technical"
