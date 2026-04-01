"""Geopolitical and market news sentiment fetcher."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from skadooch.config import Settings

try:
    import feedparser
except ImportError:
    feedparser = None

try:
    import httpx
except ImportError:
    httpx = None

logger = logging.getLogger("skadooch.data.news")


@dataclass(slots=True)
class NewsFetcher:
    """Fetches real-time news for AI sentiment analysis."""

    settings: Settings
    _cache: dict[str, list[dict[str, str]]] = None # type: ignore[assignment]
    
    def __post_init__(self) -> None:
        object.__setattr__(self, '_cache', {})

    def fetch_latest_headlines(self, symbol: str) -> list[dict[str, str]]:
        """Fetch headlines given a symbol (e.g. XTIUSD -> Oil, EURUSD -> Euro)."""
        query = self._symbol_to_query(symbol)
        
        # 1. Try NewsAPI if configured
        if self.settings.news_api_key and httpx is not None:
            try:
                headlines = self._fetch_newsapi(query)
                if headlines:
                    return headlines
            except Exception as e:
                logger.warning("NewsAPI failed for %s: %s", symbol, e)
                
        # 2. Fallback to Yahoo Finance RSS
        if feedparser is not None:
            try:
                return self._fetch_yahoo_rss(query)
            except Exception as e:
                logger.warning("Yahoo RSS failed for %s: %s", symbol, e)
                
        return []

    def _symbol_to_query(self, symbol: str) -> str:
        mapping = {
            "XTIUSD": "oil OR crude OR WTI OR OPEC",
            "XBRUSD": "Brent OR crude OR oil OR OPEC",
            "XAUUSD": "gold OR XAU",
            "XAGUSD": "silver OR XAG OR precious metals",
            "EURUSD": "EURUSD OR Eurozone OR ECB",
            "GBPUSD": "GBPUSD OR Bank of England OR pound sterling",
            "USDJPY": "USDJPY OR Federal Reserve OR Bank of Japan",
            "USDCHF": "USDCHF OR Swiss National Bank OR Federal Reserve",
            "USDCAD": "USDCAD OR Bank of Canada OR Federal Reserve",
            "AUDUSD": "AUDUSD OR Reserve Bank of Australia OR Federal Reserve",
            "NZDUSD": "NZDUSD OR Reserve Bank of New Zealand OR Federal Reserve",
            "SPX500": "S&P 500 OR SPX OR stocks",
            "US500": "S&P 500 OR SPX OR Federal Reserve",
            "NAS100": "Nasdaq 100 OR Nasdaq OR US tech stocks",
            "US30": "Dow Jones OR US30 OR blue chip stocks",
            "GER40": "DAX OR GER40 OR German stocks",
            "UK100": "FTSE 100 OR UK100 OR London stocks",
            "BTCUSD": "Bitcoin OR Crypto",
            "ETHUSD": "Ethereum OR Ether OR Crypto",
        }
        return mapping.get(symbol.upper(), symbol)

    def _fetch_newsapi(self, query: str) -> list[dict[str, str]]:
        url = "https://newsapi.org/v2/everything"
        params = {
            "q": query,
            "apiKey": self.settings.news_api_key,
            "language": "en",
            "sortBy": "publishedAt",
            "pageSize": 5, # Only need the most recent critical updates
        }
        
        response = httpx.get(url, params=params, timeout=10.0)
        response.raise_for_status()
        data = response.json()
        
        articles = data.get("articles", [])
        return [
            {
                "title": article.get("title", ""),
                "description": article.get("description", ""),
                "source": article.get("source", {}).get("name", "Unknown"),
                "published_at": article.get("publishedAt", ""),
            }
            for article in articles
            if article.get("title")
        ]

    def _fetch_yahoo_rss(self, query: str) -> list[dict[str, str]]:
        # Map some common queries to Yahoo Finance standard tickers
        ticker_map = {
            "oil": "CL=F",
            "gold": "GC=F",
            "Bitcoin": "BTC-USD",
            "EURUSD": "EURUSD=X",
            "S&P 500": "^GSPC",
        }
        
        # Simple heuristic to grab the primary keyword
        keyword = query.split(" OR ")[0]
        ticker = ticker_map.get(keyword, keyword)
        
        url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={ticker}&region=US&lang=en-US"
        feed = feedparser.parse(url)
        
        headlines = []
        for entry in feed.entries[:5]: # Top 5 recent news
            headlines.append({
                "title": entry.title,
                "description": getattr(entry, "summary", ""),
                "source": "Yahoo Finance",
                "published_at": getattr(entry, "published", ""),
            })
        return headlines
