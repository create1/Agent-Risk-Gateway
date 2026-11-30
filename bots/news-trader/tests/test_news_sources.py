"""Tests for news sources."""


import pytest
import respx
from httpx import Response

from news_trader.news.aggregator import NewsAggregator
from news_trader.news.sources import CryptoPanicSource, NewsArticle, RSSSource

from .conftest import CRYPTOPANIC_RESPONSE, RSS_FEED_CONTENT


class TestNewsArticle:
    """Tests for NewsArticle dataclass."""

    def test_article_creation(self, sample_article: NewsArticle):
        """Test creating a news article."""
        assert sample_article.id == "test:123"
        assert "Bitcoin" in sample_article.title
        assert sample_article.source == "test"

    def test_content_hash_consistency(self, sample_article: NewsArticle):
        """Test that content hash is consistent."""
        hash1 = sample_article.content_hash()
        hash2 = sample_article.content_hash()
        assert hash1 == hash2

    def test_content_hash_case_insensitive(self):
        """Test that content hash is case-insensitive."""
        article1 = NewsArticle(
            id="1",
            title="BITCOIN NEWS",
            url="https://example.com",
            source="test",
            published_at=pytest.importorskip("datetime").datetime.now(
                pytest.importorskip("datetime").timezone.utc
            ),
        )
        article2 = NewsArticle(
            id="2",
            title="bitcoin news",
            url="https://example.com",
            source="test",
            published_at=pytest.importorskip("datetime").datetime.now(
                pytest.importorskip("datetime").timezone.utc
            ),
        )
        assert article1.content_hash() == article2.content_hash()


class TestCryptoPanicSource:
    """Tests for CryptoPanic news source."""

    @respx.mock
    @pytest.mark.asyncio
    async def test_fetch_articles_success(self):
        """Test successful fetch from CryptoPanic API."""
        respx.get("https://cryptopanic.com/api/v1/posts/").mock(
            return_value=Response(200, json=CRYPTOPANIC_RESPONSE)
        )

        source = CryptoPanicSource(api_key="test-key", currencies=["BTC", "ETH"])
        articles = await source.fetch_articles()
        await source.close()

        assert len(articles) == 2
        assert articles[0].source == "cryptopanic"
        assert "cryptopanic:12345" == articles[0].id
        assert "BTC" in articles[0].currencies

    @respx.mock
    @pytest.mark.asyncio
    async def test_fetch_articles_api_error(self):
        """Test handling API errors."""
        respx.get("https://cryptopanic.com/api/v1/posts/").mock(
            return_value=Response(500, text="Internal Server Error")
        )

        source = CryptoPanicSource(api_key="test-key")
        articles = await source.fetch_articles()
        await source.close()

        assert len(articles) == 0

    @respx.mock
    @pytest.mark.asyncio
    async def test_fetch_articles_empty_response(self):
        """Test handling empty response."""
        respx.get("https://cryptopanic.com/api/v1/posts/").mock(
            return_value=Response(200, json={"results": []})
        )

        source = CryptoPanicSource(api_key="test-key")
        articles = await source.fetch_articles()
        await source.close()

        assert len(articles) == 0

    @respx.mock
    @pytest.mark.asyncio
    async def test_fetch_articles_malformed_item(self):
        """Test handling malformed items in response."""
        respx.get("https://cryptopanic.com/api/v1/posts/").mock(
            return_value=Response(
                200,
                json={
                    "results": [
                        {"id": 1},
                        {"id": 2, "title": "Valid", "url": "https://example.com"},
                    ]
                },
            )
        )

        source = CryptoPanicSource(api_key="test-key")
        articles = await source.fetch_articles()
        await source.close()

        assert len(articles) == 1
        assert articles[0].title == "Valid"


class TestRSSSource:
    """Tests for RSS news source."""

    @respx.mock
    @pytest.mark.asyncio
    async def test_fetch_articles_success(self):
        """Test successful fetch from RSS feed."""
        respx.get("https://example.com/rss.xml").mock(
            return_value=Response(200, text=RSS_FEED_CONTENT)
        )

        source = RSSSource("test-feed", "https://example.com/rss.xml")
        articles = await source.fetch_articles()
        await source.close()

        assert len(articles) == 2
        assert source.name == "test-feed"
        assert "DeFi" in articles[0].title

    @respx.mock
    @pytest.mark.asyncio
    async def test_fetch_articles_feed_error(self):
        """Test handling feed fetch errors."""
        respx.get("https://example.com/rss.xml").mock(
            return_value=Response(404, text="Not Found")
        )

        source = RSSSource("test-feed", "https://example.com/rss.xml")
        articles = await source.fetch_articles()
        await source.close()

        assert len(articles) == 0

    @respx.mock
    @pytest.mark.asyncio
    async def test_fetch_articles_invalid_xml(self):
        """Test handling invalid XML."""
        respx.get("https://example.com/rss.xml").mock(
            return_value=Response(200, text="not valid xml <")
        )

        source = RSSSource("test-feed", "https://example.com/rss.xml")
        articles = await source.fetch_articles()
        await source.close()

        assert len(articles) == 0


class TestNewsAggregator:
    """Tests for news aggregation."""

    @respx.mock
    @pytest.mark.asyncio
    async def test_aggregator_fetches_from_all_sources(self):
        """Test aggregator fetches from all sources."""
        respx.get("https://cryptopanic.com/api/v1/posts/").mock(
            return_value=Response(200, json=CRYPTOPANIC_RESPONSE)
        )
        respx.get("https://example.com/rss.xml").mock(
            return_value=Response(200, text=RSS_FEED_CONTENT)
        )

        sources = [
            CryptoPanicSource(api_key="test-key"),
            RSSSource("test", "https://example.com/rss.xml"),
        ]
        aggregator = NewsAggregator(sources)

        articles = await aggregator.fetch_new_articles()
        await aggregator.close()

        assert len(articles) == 4

    @respx.mock
    @pytest.mark.asyncio
    async def test_aggregator_deduplicates(self):
        """Test aggregator deduplicates articles."""
        response = {
            "results": [
                {
                    "id": 1,
                    "title": "Same Title",
                    "url": "https://example.com/1",
                    "published_at": "2024-01-15T10:00:00Z",
                    "currencies": [],
                },
                {
                    "id": 2,
                    "title": "Same Title",
                    "url": "https://example.com/2",
                    "published_at": "2024-01-15T10:00:00Z",
                    "currencies": [],
                },
            ]
        }
        respx.get("https://cryptopanic.com/api/v1/posts/").mock(
            return_value=Response(200, json=response)
        )

        sources = [CryptoPanicSource(api_key="test-key")]
        aggregator = NewsAggregator(sources)

        articles = await aggregator.fetch_new_articles()

        assert len(articles) == 1

        articles2 = await aggregator.fetch_new_articles()

        assert len(articles2) == 0
        await aggregator.close()

    @respx.mock
    @pytest.mark.asyncio
    async def test_aggregator_handles_source_failure(self):
        """Test aggregator continues when one source fails."""
        respx.get("https://cryptopanic.com/api/v1/posts/").mock(
            return_value=Response(500, text="Error")
        )
        respx.get("https://example.com/rss.xml").mock(
            return_value=Response(200, text=RSS_FEED_CONTENT)
        )

        sources = [
            CryptoPanicSource(api_key="test-key"),
            RSSSource("test", "https://example.com/rss.xml"),
        ]
        aggregator = NewsAggregator(sources)

        articles = await aggregator.fetch_new_articles()
        await aggregator.close()

        assert len(articles) == 2
