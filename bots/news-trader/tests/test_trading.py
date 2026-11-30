"""Tests for trading strategy."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from news_trader.news.sources import NewsArticle
from news_trader.sentiment.analyzer import SentimentResult
from news_trader.trading.gateway_client import GatewayClient, OrderResult
from news_trader.trading.strategy import TradeSignal, TradingStrategy


class TestTradeSignal:
    """Tests for TradeSignal dataclass."""

    def test_trade_signal_creation(self, sample_article: NewsArticle):
        """Test creating a trade signal."""
        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["BTC/USD"],
            reasoning="Bullish news",
        )
        signal = TradeSignal(
            symbol="BTC/USD",
            side="buy",
            size_usd=200.0,
            reason="[BULLISH 90%] Bitcoin ETF approved",
            article=sample_article,
            sentiment=sentiment,
        )

        assert signal.symbol == "BTC/USD"
        assert signal.side == "buy"
        assert signal.size_usd == 200.0


class TestTradingStrategy:
    """Tests for TradingStrategy."""

    @pytest.fixture
    def mock_gateway(self):
        """Create a mock gateway client."""
        gateway = AsyncMock(spec=GatewayClient)
        gateway.get_ticker = AsyncMock(
            return_value={"symbol": "BTC/USD", "last": "50000.00"}
        )
        gateway.place_order = AsyncMock(
            return_value=OrderResult(
                success=True, order_id="order-123", status="open"
            )
        )
        return gateway

    @pytest.fixture
    def strategy(self, mock_gateway):
        """Create a trading strategy for testing."""
        return TradingStrategy(
            gateway_client=mock_gateway,
            symbols=["BTC/USD", "ETH/USD"],
            confidence_threshold_buy=0.7,
            confidence_threshold_sell=0.7,
            base_position_size_usd=100.0,
            max_position_size_usd=500.0,
            cooldown_seconds=300.0,
        )

    def test_evaluate_bullish_high_confidence(
        self, strategy, sample_article: NewsArticle
    ):
        """Test evaluating bullish signal with high confidence."""
        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["BTC/USD"],
            reasoning="Very bullish",
        )

        signal = strategy.evaluate_signal(sample_article, sentiment)

        assert signal is not None
        assert signal.symbol == "BTC/USD"
        assert signal.side == "buy"
        assert signal.size_usd > 100.0

    def test_evaluate_bullish_low_confidence(
        self, strategy, sample_article: NewsArticle
    ):
        """Test evaluating bullish signal with low confidence."""
        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.5,
            affected_symbols=["BTC/USD"],
            reasoning="Somewhat bullish",
        )

        signal = strategy.evaluate_signal(sample_article, sentiment)

        assert signal is None

    def test_evaluate_bearish_high_confidence(
        self, strategy, bearish_article: NewsArticle
    ):
        """Test evaluating bearish signal with high confidence."""
        sentiment = SentimentResult(
            sentiment="bearish",
            confidence=0.85,
            affected_symbols=["BTC/USD"],
            reasoning="Very bearish",
        )

        signal = strategy.evaluate_signal(bearish_article, sentiment)

        assert signal is not None
        assert signal.symbol == "BTC/USD"
        assert signal.side == "sell"

    def test_evaluate_neutral(self, strategy, neutral_article: NewsArticle):
        """Test evaluating neutral sentiment."""
        sentiment = SentimentResult(
            sentiment="neutral",
            confidence=0.8,
            affected_symbols=["BTC/USD"],
            reasoning="No clear direction",
        )

        signal = strategy.evaluate_signal(neutral_article, sentiment)

        assert signal is None

    def test_evaluate_unknown_symbol(self, strategy, sample_article: NewsArticle):
        """Test evaluating signal for unknown symbol."""
        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["DOGE/USD"],
            reasoning="Bullish for DOGE",
        )

        signal = strategy.evaluate_signal(sample_article, sentiment)

        assert signal is None

    def test_evaluate_in_cooldown(self, strategy, sample_article: NewsArticle):
        """Test evaluating signal when symbol is in cooldown."""
        strategy._last_trade_time["BTC/USD"] = datetime.now(UTC)

        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["BTC/USD"],
            reasoning="Bullish",
        )

        signal = strategy.evaluate_signal(sample_article, sentiment)

        assert signal is None

    def test_evaluate_cooldown_expired(self, strategy, sample_article: NewsArticle):
        """Test evaluating signal when cooldown has expired."""
        strategy._last_trade_time["BTC/USD"] = datetime.now(UTC) - timedelta(seconds=400)

        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["BTC/USD"],
            reasoning="Bullish",
        )

        signal = strategy.evaluate_signal(sample_article, sentiment)

        assert signal is not None

    def test_position_size_scaling(self, strategy, sample_article: NewsArticle):
        """Test position size scales with confidence."""
        sentiment_high = SentimentResult(
            sentiment="bullish",
            confidence=1.0,
            affected_symbols=["BTC/USD"],
            reasoning="Very high confidence",
        )
        sentiment_low = SentimentResult(
            sentiment="bullish",
            confidence=0.7,
            affected_symbols=["BTC/USD"],
            reasoning="Lower confidence",
        )

        signal_high = strategy.evaluate_signal(sample_article, sentiment_high)
        strategy._last_trade_time.clear()
        signal_low = strategy.evaluate_signal(sample_article, sentiment_low)

        assert signal_high is not None
        assert signal_low is not None
        assert signal_high.size_usd > signal_low.size_usd

    def test_reason_format(self, strategy, sample_article: NewsArticle):
        """Test order reason formatting."""
        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["BTC/USD"],
            reasoning="Bullish news",
        )

        signal = strategy.evaluate_signal(sample_article, sentiment)

        assert signal is not None
        assert "[BULLISH 90%]" in signal.reason
        assert sample_article.title[:50] in signal.reason

    @pytest.mark.asyncio
    async def test_execute_signal_success(
        self, strategy, mock_gateway, sample_article: NewsArticle
    ):
        """Test successful signal execution."""
        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["BTC/USD"],
            reasoning="Bullish",
        )
        signal = TradeSignal(
            symbol="BTC/USD",
            side="buy",
            size_usd=200.0,
            reason="[BULLISH 90%] Test headline",
            article=sample_article,
            sentiment=sentiment,
        )

        result = await strategy.execute_signal(signal)

        assert result.success
        assert result.order_id == "order-123"
        assert "BTC/USD" in strategy._last_trade_time

    @pytest.mark.asyncio
    async def test_execute_signal_ticker_unavailable(
        self, strategy, mock_gateway, sample_article: NewsArticle
    ):
        """Test signal execution when ticker unavailable."""
        mock_gateway.get_ticker = AsyncMock(return_value=None)

        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["BTC/USD"],
            reasoning="Bullish",
        )
        signal = TradeSignal(
            symbol="BTC/USD",
            side="buy",
            size_usd=200.0,
            reason="[BULLISH 90%] Test",
            article=sample_article,
            sentiment=sentiment,
        )

        result = await strategy.execute_signal(signal)

        assert not result.success
        assert result.error_code == "TICKER_UNAVAILABLE"

    @pytest.mark.asyncio
    async def test_execute_signal_invalid_price(
        self, strategy, mock_gateway, sample_article: NewsArticle
    ):
        """Test signal execution with invalid price."""
        mock_gateway.get_ticker = AsyncMock(return_value={"symbol": "BTC/USD", "last": "0"})

        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["BTC/USD"],
            reasoning="Bullish",
        )
        signal = TradeSignal(
            symbol="BTC/USD",
            side="buy",
            size_usd=200.0,
            reason="[BULLISH 90%] Test",
            article=sample_article,
            sentiment=sentiment,
        )

        result = await strategy.execute_signal(signal)

        assert not result.success
        assert result.error_code == "INVALID_PRICE"

    @pytest.mark.asyncio
    async def test_execute_signal_order_failure(
        self, strategy, mock_gateway, sample_article: NewsArticle
    ):
        """Test signal execution when order fails."""
        mock_gateway.place_order = AsyncMock(
            return_value=OrderResult(
                success=False,
                error_code="POLICY_DENIED",
                error_message="Max position exceeded",
            )
        )

        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["BTC/USD"],
            reasoning="Bullish",
        )
        signal = TradeSignal(
            symbol="BTC/USD",
            side="buy",
            size_usd=200.0,
            reason="[BULLISH 90%] Test",
            article=sample_article,
            sentiment=sentiment,
        )

        result = await strategy.execute_signal(signal)

        assert not result.success
        assert result.error_code == "POLICY_DENIED"
        assert "BTC/USD" not in strategy._last_trade_time

    @pytest.mark.asyncio
    async def test_execute_signal_calculates_amount(
        self, strategy, mock_gateway, sample_article: NewsArticle
    ):
        """Test that signal execution calculates correct amount."""
        sentiment = SentimentResult(
            sentiment="bullish",
            confidence=0.9,
            affected_symbols=["BTC/USD"],
            reasoning="Bullish",
        )
        signal = TradeSignal(
            symbol="BTC/USD",
            side="buy",
            size_usd=200.0,
            reason="[BULLISH 90%] Test",
            article=sample_article,
            sentiment=sentiment,
        )

        await strategy.execute_signal(signal)

        mock_gateway.place_order.assert_called_once()
        call_kwargs = mock_gateway.place_order.call_args.kwargs
        amount = call_kwargs["amount"]
        assert amount == Decimal("200.0") / Decimal("50000.00")
