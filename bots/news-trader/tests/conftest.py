"""Test fixtures for news trader."""

from datetime import UTC, datetime

import pytest

from news_trader.news.sources import NewsArticle


@pytest.fixture
def sample_article() -> NewsArticle:
    """Create a sample news article for testing."""
    return NewsArticle(
        id="test:123",
        title="Bitcoin ETF approved by SEC, institutional adoption expected",
        url="https://example.com/article/123",
        source="test",
        published_at=datetime.now(UTC),
        summary="The SEC has approved several Bitcoin ETF applications.",
        currencies=["BTC"],
    )


@pytest.fixture
def bearish_article() -> NewsArticle:
    """Create a bearish news article for testing."""
    return NewsArticle(
        id="test:456",
        title="Major exchange hacked, $500M in crypto stolen",
        url="https://example.com/article/456",
        source="test",
        published_at=datetime.now(UTC),
        summary="Hackers exploited a vulnerability in a major exchange.",
        currencies=["BTC", "ETH"],
    )


@pytest.fixture
def neutral_article() -> NewsArticle:
    """Create a neutral news article for testing."""
    return NewsArticle(
        id="test:789",
        title="Crypto market consolidates after volatile week",
        url="https://example.com/article/789",
        source="test",
        published_at=datetime.now(UTC),
        summary="Markets are sideways as traders await economic data.",
        currencies=[],
    )


CRYPTOPANIC_RESPONSE = {
    "results": [
        {
            "id": 12345,
            "title": "Bitcoin price reaches new all-time high",
            "url": "https://cryptopanic.com/news/12345/",
            "published_at": "2024-01-15T10:30:00Z",
            "currencies": [{"code": "BTC"}],
        },
        {
            "id": 12346,
            "title": "Ethereum 2.0 upgrade successfully deployed",
            "url": "https://cryptopanic.com/news/12346/",
            "published_at": "2024-01-15T09:00:00Z",
            "currencies": [{"code": "ETH"}],
        },
    ]
}


RSS_FEED_CONTENT = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Test Crypto News</title>
    <item>
      <title>DeFi protocol launches new feature</title>
      <link>https://example.com/defi-launch</link>
      <pubDate>Mon, 15 Jan 2024 12:00:00 GMT</pubDate>
      <description>A major DeFi protocol announced new features today.</description>
    </item>
    <item>
      <title>Regulatory clarity coming to crypto markets</title>
      <link>https://example.com/regulation</link>
      <pubDate>Mon, 15 Jan 2024 11:00:00 GMT</pubDate>
      <description>Lawmakers are working on clearer crypto regulations.</description>
    </item>
  </channel>
</rss>
"""
