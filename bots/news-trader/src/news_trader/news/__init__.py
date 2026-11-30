"""News ingestion module."""

from news_trader.news.aggregator import NewsAggregator
from news_trader.news.sources import (
    CryptoPanicSource,
    NewsArticle,
    NewsSource,
    RSSSource,
)

__all__ = [
    "CryptoPanicSource",
    "NewsAggregator",
    "NewsArticle",
    "NewsSource",
    "RSSSource",
]
