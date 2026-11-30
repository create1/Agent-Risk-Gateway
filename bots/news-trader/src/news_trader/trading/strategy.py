"""Trading strategy based on news sentiment."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

import structlog

from news_trader.news.sources import NewsArticle
from news_trader.sentiment.analyzer import SentimentResult
from news_trader.trading.gateway_client import GatewayClient, OrderResult

logger = structlog.get_logger(__name__)


@dataclass
class TradeSignal:
    """A trading signal from news analysis."""

    symbol: str
    side: Literal["buy", "sell"]
    size_usd: float
    reason: str
    article: NewsArticle
    sentiment: SentimentResult


class TradingStrategy:
    """News-driven trading strategy."""

    def __init__(
        self,
        gateway_client: GatewayClient,
        symbols: list[str],
        confidence_threshold_buy: float = 0.7,
        confidence_threshold_sell: float = 0.7,
        base_position_size_usd: float = 100.0,
        max_position_size_usd: float = 500.0,
        cooldown_seconds: float = 300.0,
    ):
        self._gateway = gateway_client
        self._symbols = set(symbols)
        self._conf_buy = confidence_threshold_buy
        self._conf_sell = confidence_threshold_sell
        self._base_size = base_position_size_usd
        self._max_size = max_position_size_usd
        self._cooldown = timedelta(seconds=cooldown_seconds)

        self._last_trade_time: dict[str, datetime] = {}

    def evaluate_signal(
        self,
        article: NewsArticle,
        sentiment: SentimentResult,
    ) -> TradeSignal | None:
        """Evaluate whether to generate a trade signal from sentiment."""
        if sentiment.sentiment == "neutral":
            return None

        for symbol in sentiment.affected_symbols:
            if symbol not in self._symbols:
                continue

            if self._is_in_cooldown(symbol):
                logger.debug(
                    "symbol_in_cooldown",
                    symbol=symbol,
                    article_id=article.id,
                )
                continue

            if sentiment.sentiment == "bullish":
                if sentiment.confidence >= self._conf_buy:
                    size = self._calculate_position_size(sentiment.confidence)
                    return TradeSignal(
                        symbol=symbol,
                        side="buy",
                        size_usd=size,
                        reason=self._format_reason(article, sentiment),
                        article=article,
                        sentiment=sentiment,
                    )

            elif sentiment.sentiment == "bearish":
                if sentiment.confidence >= self._conf_sell:
                    size = self._calculate_position_size(sentiment.confidence)
                    return TradeSignal(
                        symbol=symbol,
                        side="sell",
                        size_usd=size,
                        reason=self._format_reason(article, sentiment),
                        article=article,
                        sentiment=sentiment,
                    )

        return None

    def _is_in_cooldown(self, symbol: str) -> bool:
        """Check if symbol is in cooldown period."""
        if symbol not in self._last_trade_time:
            return False

        last_trade = self._last_trade_time[symbol]
        return datetime.now(UTC) - last_trade < self._cooldown

    def _calculate_position_size(self, confidence: float) -> float:
        """Calculate position size based on confidence."""
        scale = (confidence - 0.5) / 0.5
        size = self._base_size + (self._max_size - self._base_size) * scale
        return min(size, self._max_size)

    def _format_reason(
        self,
        article: NewsArticle,
        sentiment: SentimentResult,
    ) -> str:
        """Format the order reason from article and sentiment."""
        reason = f"[{sentiment.sentiment.upper()} {sentiment.confidence:.0%}] {article.title}"
        return reason[:500]

    async def execute_signal(self, signal: TradeSignal) -> OrderResult:
        """Execute a trade signal through the gateway."""
        ticker = await self._gateway.get_ticker(signal.symbol)
        if not ticker:
            logger.error(
                "ticker_unavailable",
                symbol=signal.symbol,
            )
            return OrderResult(
                success=False,
                error_code="TICKER_UNAVAILABLE",
                error_message=f"Could not get ticker for {signal.symbol}",
            )

        price = Decimal(ticker.get("last", "0"))
        if price <= 0:
            logger.error(
                "invalid_price",
                symbol=signal.symbol,
                price=str(price),
            )
            return OrderResult(
                success=False,
                error_code="INVALID_PRICE",
                error_message=f"Invalid price for {signal.symbol}",
            )

        amount = Decimal(str(signal.size_usd)) / price

        logger.info(
            "executing_trade",
            symbol=signal.symbol,
            side=signal.side,
            amount=str(amount),
            price=str(price),
            reason=signal.reason[:100],
        )

        result = await self._gateway.place_order(
            symbol=signal.symbol,
            side=signal.side,
            order_type="market",
            amount=amount,
            reason=signal.reason,
        )

        if result.success:
            self._last_trade_time[signal.symbol] = datetime.now(UTC)
            logger.info(
                "trade_executed",
                symbol=signal.symbol,
                side=signal.side,
                order_id=result.order_id,
                status=result.status,
            )
        else:
            logger.warning(
                "trade_failed",
                symbol=signal.symbol,
                side=signal.side,
                error_code=result.error_code,
                error_message=result.error_message,
            )

        return result
