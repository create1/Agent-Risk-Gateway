"""Main entry point for the news trader bot."""

import asyncio
import signal
import sys

import structlog

from news_trader.config import Settings, get_settings
from news_trader.news.aggregator import NewsAggregator
from news_trader.news.sources import CryptoPanicSource, NewsSource, RSSSource
from news_trader.sentiment.analyzer import SentimentAnalyzer
from news_trader.trading.gateway_client import GatewayClient
from news_trader.trading.strategy import TradingStrategy

structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.PrintLoggerFactory(),
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger(__name__)


class NewsTraderBot:
    """The main news trader bot."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._running = False

        self._gateway = GatewayClient(
            gateway_url=settings.gateway_url,
            agent_token=settings.agent_token.get_secret_value(),
        )

        sources = self._create_sources(settings)
        self._aggregator = NewsAggregator(sources)

        llm_api_key = self._get_llm_api_key(settings)
        self._analyzer = SentimentAnalyzer(
            provider=settings.llm_provider,
            api_key=llm_api_key,
            model=settings.llm_model,
            allowed_symbols=settings.symbols,
        )

        self._strategy = TradingStrategy(
            gateway_client=self._gateway,
            symbols=settings.symbols,
            confidence_threshold_buy=settings.confidence_threshold_buy,
            confidence_threshold_sell=settings.confidence_threshold_sell,
            base_position_size_usd=settings.base_position_size_usd,
            max_position_size_usd=settings.max_position_size_usd,
            cooldown_seconds=settings.cooldown_seconds,
        )

    def _create_sources(self, settings: Settings) -> list[NewsSource]:
        """Create news sources based on settings."""
        sources: list[NewsSource] = []

        if settings.enable_cryptopanic and settings.cryptopanic_api_key:
            currencies = [s.split("/")[0] for s in settings.symbols]
            sources.append(
                CryptoPanicSource(
                    api_key=settings.cryptopanic_api_key.get_secret_value(),
                    currencies=currencies,
                )
            )
            logger.info("enabled_source", source="cryptopanic")

        if settings.enable_rss:
            sources.append(RSSSource("coindesk", settings.coindesk_rss_url))
            sources.append(RSSSource("theblock", settings.theblock_rss_url))
            logger.info("enabled_source", source="rss_feeds")

        return sources

    def _get_llm_api_key(self, settings: Settings) -> str:
        """Get the LLM API key based on provider."""
        if settings.llm_provider == "anthropic":
            if settings.anthropic_api_key:
                return settings.anthropic_api_key.get_secret_value()
            raise ValueError("ANTHROPIC_API_KEY required when llm_provider=anthropic")
        else:
            if settings.openai_api_key:
                return settings.openai_api_key.get_secret_value()
            raise ValueError("OPENAI_API_KEY required when llm_provider=openai")

    async def start(self) -> None:
        """Start the bot."""
        logger.info(
            "starting_news_trader",
            symbols=self._settings.symbols,
            poll_interval=self._settings.poll_interval_seconds,
        )

        status = await self._gateway.get_status()
        if status is None:
            logger.error("gateway_connection_failed")
            raise RuntimeError("Failed to connect to gateway")

        if status.killed:
            logger.error(
                "agent_killed",
                reason=status.kill_reason,
            )
            raise RuntimeError(f"Agent is killed: {status.kill_reason}")

        logger.info(
            "gateway_connected",
            agent_id=status.agent_id,
            agent_name=status.agent_name,
            mode=status.mode,
            status=status.status,
        )

        self._running = True
        await self._run_loop()

    async def _run_loop(self) -> None:
        """Main polling loop."""
        while self._running:
            try:
                await self._poll_cycle()
            except Exception as e:
                logger.exception("poll_cycle_error", error=str(e))

            await asyncio.sleep(self._settings.poll_interval_seconds)

    async def _poll_cycle(self) -> None:
        """Single polling cycle."""
        articles = await self._aggregator.fetch_new_articles()

        if not articles:
            logger.debug("no_new_articles")
            return

        for article in articles:
            try:
                sentiment = await self._analyzer.analyze(article)
                if sentiment is None:
                    continue

                signal = self._strategy.evaluate_signal(article, sentiment)
                if signal is not None:
                    await self._strategy.execute_signal(signal)

            except Exception as e:
                logger.exception(
                    "article_processing_error",
                    article_id=article.id,
                    error=str(e),
                )

    async def stop(self) -> None:
        """Stop the bot."""
        logger.info("stopping_news_trader")
        self._running = False

        await self._aggregator.close()
        await self._analyzer.close()
        await self._gateway.close()

        logger.info("news_trader_stopped")


def main() -> None:
    """Entry point."""
    settings = get_settings()
    bot = NewsTraderBot(settings)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def handle_signal(sig: int, frame: object) -> None:
        logger.info("received_signal", signal=sig)
        loop.create_task(bot.stop())

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    try:
        loop.run_until_complete(bot.start())
    except KeyboardInterrupt:
        logger.info("keyboard_interrupt")
    except Exception as e:
        logger.exception("bot_error", error=str(e))
        sys.exit(1)
    finally:
        loop.run_until_complete(bot.stop())
        loop.close()


if __name__ == "__main__":
    main()
