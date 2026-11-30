"""News source implementations."""

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import feedparser
import httpx
import structlog

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class NewsArticle:
    """A news article from any source."""

    id: str
    title: str
    url: str
    source: str
    published_at: datetime
    summary: str = ""
    currencies: list[str] = field(default_factory=list)

    def content_hash(self) -> str:
        """Generate a hash for deduplication based on title."""
        return hashlib.sha256(self.title.lower().encode()).hexdigest()[:16]


class NewsSource(ABC):
    """Base class for news sources."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Source name for logging."""
        ...

    @abstractmethod
    async def fetch_articles(self) -> list[NewsArticle]:
        """Fetch recent articles from this source."""
        ...


class CryptoPanicSource(NewsSource):
    """CryptoPanic API news source."""

    API_BASE = "https://cryptopanic.com/api/v1"

    def __init__(self, api_key: str, currencies: list[str] | None = None):
        self._api_key = api_key
        self._currencies = currencies or ["BTC", "ETH"]
        self._client: httpx.AsyncClient | None = None

    @property
    def name(self) -> str:
        return "cryptopanic"

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=30.0)
        return self._client

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def fetch_articles(self) -> list[NewsArticle]:
        """Fetch articles from CryptoPanic API."""
        client = await self._get_client()
        articles: list[NewsArticle] = []

        currencies_param = ",".join(self._currencies)
        url = f"{self.API_BASE}/posts/"
        params = {
            "auth_token": self._api_key,
            "currencies": currencies_param,
            "filter": "hot",
            "public": "true",
        }

        try:
            response = await client.get(url, params=params)
            response.raise_for_status()
            data = response.json()

            for item in data.get("results", []):
                article = self._parse_article(item)
                if article:
                    articles.append(article)

            logger.debug(
                "cryptopanic_fetch_complete",
                article_count=len(articles),
            )

        except httpx.HTTPError as e:
            logger.warning("cryptopanic_fetch_failed", error=str(e))
        except Exception as e:
            logger.exception("cryptopanic_parse_error", error=str(e))

        return articles

    def _parse_article(self, item: dict[str, Any]) -> NewsArticle | None:
        """Parse a CryptoPanic API response item."""
        try:
            article_id = str(item.get("id", ""))
            title = item.get("title", "")
            url = item.get("url", "")

            if not all([article_id, title, url]):
                return None

            published_str = item.get("published_at", "")
            try:
                published_at = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                published_at = datetime.now(UTC)

            currencies = []
            for curr in item.get("currencies", []):
                if code := curr.get("code"):
                    currencies.append(code)

            return NewsArticle(
                id=f"cryptopanic:{article_id}",
                title=title,
                url=url,
                source="cryptopanic",
                published_at=published_at,
                summary="",
                currencies=currencies,
            )
        except Exception:
            return None


class RSSSource(NewsSource):
    """RSS feed news source."""

    def __init__(self, name: str, feed_url: str):
        self._name = name
        self._feed_url = feed_url
        self._client: httpx.AsyncClient | None = None

    @property
    def name(self) -> str:
        return self._name

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=30.0)
        return self._client

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def fetch_articles(self) -> list[NewsArticle]:
        """Fetch articles from RSS feed."""
        client = await self._get_client()
        articles: list[NewsArticle] = []

        try:
            response = await client.get(self._feed_url)
            response.raise_for_status()

            feed = feedparser.parse(response.text)

            for entry in feed.entries[:20]:
                article = self._parse_entry(entry)
                if article:
                    articles.append(article)

            logger.debug(
                "rss_fetch_complete",
                source=self._name,
                article_count=len(articles),
            )

        except httpx.HTTPError as e:
            logger.warning("rss_fetch_failed", source=self._name, error=str(e))
        except Exception as e:
            logger.exception("rss_parse_error", source=self._name, error=str(e))

        return articles

    def _parse_entry(self, entry: Any) -> NewsArticle | None:
        """Parse an RSS feed entry."""
        try:
            title = getattr(entry, "title", "")
            link = getattr(entry, "link", "")

            if not title or not link:
                return None

            entry_id = getattr(entry, "id", link)
            summary = getattr(entry, "summary", "")

            published_at = datetime.now(UTC)
            if hasattr(entry, "published_parsed") and entry.published_parsed:
                try:
                    import time

                    published_at = datetime.fromtimestamp(
                        time.mktime(entry.published_parsed), tz=UTC
                    )
                except (ValueError, TypeError, OverflowError):
                    pass

            return NewsArticle(
                id=f"{self._name}:{entry_id}",
                title=title,
                url=link,
                source=self._name,
                published_at=published_at,
                summary=summary[:500] if summary else "",
                currencies=[],
            )
        except Exception:
            return None
