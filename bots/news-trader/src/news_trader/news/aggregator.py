"""News aggregation and deduplication."""

import asyncio
from datetime import UTC, datetime, timedelta

import structlog

from news_trader.news.sources import NewsArticle, NewsSource

logger = structlog.get_logger(__name__)


class NewsAggregator:
    """Aggregates news from multiple sources with deduplication."""

    def __init__(
        self,
        sources: list[NewsSource],
        dedup_window_hours: int = 24,
    ):
        self._sources = sources
        self._dedup_window = timedelta(hours=dedup_window_hours)
        self._seen_hashes: dict[str, datetime] = {}

    async def fetch_new_articles(self) -> list[NewsArticle]:
        """Fetch and deduplicate articles from all sources."""
        self._cleanup_old_hashes()

        all_articles: list[NewsArticle] = []
        fetch_tasks = [source.fetch_articles() for source in self._sources]
        results = await asyncio.gather(*fetch_tasks, return_exceptions=True)

        for source, result in zip(self._sources, results, strict=False):
            if isinstance(result, Exception):
                logger.warning(
                    "source_fetch_error",
                    source=source.name,
                    error=str(result),
                )
                continue
            all_articles.extend(result)

        new_articles = self._deduplicate(all_articles)
        new_articles.sort(key=lambda a: a.published_at, reverse=True)

        logger.info(
            "aggregation_complete",
            total_fetched=len(all_articles),
            new_articles=len(new_articles),
        )

        return new_articles

    def _deduplicate(self, articles: list[NewsArticle]) -> list[NewsArticle]:
        """Remove duplicate articles based on content hash."""
        new_articles: list[NewsArticle] = []
        now = datetime.now(UTC)

        for article in articles:
            content_hash = article.content_hash()
            if content_hash not in self._seen_hashes:
                self._seen_hashes[content_hash] = now
                new_articles.append(article)

        return new_articles

    def _cleanup_old_hashes(self) -> None:
        """Remove old hashes outside the dedup window."""
        cutoff = datetime.now(UTC) - self._dedup_window
        self._seen_hashes = {
            h: ts for h, ts in self._seen_hashes.items() if ts > cutoff
        }

    async def close(self) -> None:
        """Close all news sources."""
        for source in self._sources:
            if hasattr(source, "close"):
                await source.close()
