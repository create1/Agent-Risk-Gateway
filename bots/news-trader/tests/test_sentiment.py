"""Tests for sentiment analysis."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from news_trader.news.sources import NewsArticle
from news_trader.sentiment.analyzer import SentimentAnalyzer, SentimentResult


class TestSentimentResult:
    """Tests for SentimentResult dataclass."""

    def test_sentiment_result_creation(self):
        """Test creating a sentiment result."""
        result = SentimentResult(
            sentiment="bullish",
            confidence=0.85,
            affected_symbols=["BTC/USD"],
            reasoning="ETF approval is bullish for Bitcoin",
        )

        assert result.sentiment == "bullish"
        assert result.confidence == 0.85
        assert result.affected_symbols == ["BTC/USD"]


class TestSentimentAnalyzer:
    """Tests for SentimentAnalyzer."""

    @pytest.fixture
    def analyzer(self):
        """Create a sentiment analyzer for testing."""
        return SentimentAnalyzer(
            provider="anthropic",
            api_key="test-key",
            model="claude-sonnet-4-20250514",
            allowed_symbols=["BTC/USD", "ETH/USD"],
        )

    @pytest.fixture
    def bullish_response(self):
        """Sample bullish LLM response."""
        return json.dumps(
            {
                "sentiment": "bullish",
                "confidence": 0.9,
                "affected_symbols": ["BTC/USD"],
                "reasoning": "ETF approval signals institutional adoption",
            }
        )

    @pytest.fixture
    def bearish_response(self):
        """Sample bearish LLM response."""
        return json.dumps(
            {
                "sentiment": "bearish",
                "confidence": 0.85,
                "affected_symbols": ["BTC/USD", "ETH/USD"],
                "reasoning": "Exchange hack causes market uncertainty",
            }
        )

    @pytest.fixture
    def neutral_response(self):
        """Sample neutral LLM response."""
        return json.dumps(
            {
                "sentiment": "neutral",
                "confidence": 0.6,
                "affected_symbols": [],
                "reasoning": "Market consolidation with no clear direction",
            }
        )

    @pytest.mark.asyncio
    async def test_analyze_bullish(
        self, analyzer, sample_article: NewsArticle, bullish_response
    ):
        """Test analyzing bullish news."""
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.content = [MagicMock(text=bullish_response)]
        mock_client.messages.create = AsyncMock(return_value=mock_response)

        with patch.object(analyzer, "_get_anthropic_client", return_value=mock_client):
            result = await analyzer.analyze(sample_article)

        assert result is not None
        assert result.sentiment == "bullish"
        assert result.confidence == 0.9
        assert "BTC/USD" in result.affected_symbols

    @pytest.mark.asyncio
    async def test_analyze_bearish(
        self, analyzer, bearish_article: NewsArticle, bearish_response
    ):
        """Test analyzing bearish news."""
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.content = [MagicMock(text=bearish_response)]
        mock_client.messages.create = AsyncMock(return_value=mock_response)

        with patch.object(analyzer, "_get_anthropic_client", return_value=mock_client):
            result = await analyzer.analyze(bearish_article)

        assert result is not None
        assert result.sentiment == "bearish"
        assert result.confidence == 0.85

    @pytest.mark.asyncio
    async def test_analyze_neutral(
        self, analyzer, neutral_article: NewsArticle, neutral_response
    ):
        """Test analyzing neutral news."""
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.content = [MagicMock(text=neutral_response)]
        mock_client.messages.create = AsyncMock(return_value=mock_response)

        with patch.object(analyzer, "_get_anthropic_client", return_value=mock_client):
            result = await analyzer.analyze(neutral_article)

        assert result is not None
        assert result.sentiment == "neutral"

    @pytest.mark.asyncio
    async def test_analyze_with_code_block(self, analyzer, sample_article: NewsArticle):
        """Test parsing response wrapped in code block."""
        response_text = """```json
{
    "sentiment": "bullish",
    "confidence": 0.8,
    "affected_symbols": ["BTC/USD"],
    "reasoning": "Positive news"
}
```"""
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.content = [MagicMock(text=response_text)]
        mock_client.messages.create = AsyncMock(return_value=mock_response)

        with patch.object(analyzer, "_get_anthropic_client", return_value=mock_client):
            result = await analyzer.analyze(sample_article)

        assert result is not None
        assert result.sentiment == "bullish"

    @pytest.mark.asyncio
    async def test_analyze_invalid_json(self, analyzer, sample_article: NewsArticle):
        """Test handling invalid JSON response."""
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.content = [MagicMock(text="not valid json")]
        mock_client.messages.create = AsyncMock(return_value=mock_response)

        with patch.object(analyzer, "_get_anthropic_client", return_value=mock_client):
            result = await analyzer.analyze(sample_article)

        assert result is None

    @pytest.mark.asyncio
    async def test_analyze_clamps_confidence(self, analyzer, sample_article: NewsArticle):
        """Test that confidence is clamped to [0, 1]."""
        response_text = json.dumps(
            {
                "sentiment": "bullish",
                "confidence": 1.5,
                "affected_symbols": ["BTC/USD"],
                "reasoning": "Very bullish",
            }
        )
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.content = [MagicMock(text=response_text)]
        mock_client.messages.create = AsyncMock(return_value=mock_response)

        with patch.object(analyzer, "_get_anthropic_client", return_value=mock_client):
            result = await analyzer.analyze(sample_article)

        assert result is not None
        assert result.confidence == 1.0

    @pytest.mark.asyncio
    async def test_analyze_filters_invalid_symbols(
        self, analyzer, sample_article: NewsArticle
    ):
        """Test that invalid symbols are filtered out."""
        response_text = json.dumps(
            {
                "sentiment": "bullish",
                "confidence": 0.8,
                "affected_symbols": ["BTC/USD", "INVALID/USD", "DOGE/USD"],
                "reasoning": "Some coins affected",
            }
        )
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.content = [MagicMock(text=response_text)]
        mock_client.messages.create = AsyncMock(return_value=mock_response)

        with patch.object(analyzer, "_get_anthropic_client", return_value=mock_client):
            result = await analyzer.analyze(sample_article)

        assert result is not None
        assert result.affected_symbols == ["BTC/USD"]

    @pytest.mark.asyncio
    async def test_analyze_fallback_to_article_currencies(
        self, analyzer, sample_article: NewsArticle
    ):
        """Test fallback to article currencies when LLM returns none."""
        response_text = json.dumps(
            {
                "sentiment": "bullish",
                "confidence": 0.8,
                "affected_symbols": [],
                "reasoning": "Positive news",
            }
        )
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.content = [MagicMock(text=response_text)]
        mock_client.messages.create = AsyncMock(return_value=mock_response)

        with patch.object(analyzer, "_get_anthropic_client", return_value=mock_client):
            result = await analyzer.analyze(sample_article)

        assert result is not None
        assert "BTC/USD" in result.affected_symbols

    @pytest.mark.asyncio
    async def test_analyze_api_error(self, analyzer, sample_article: NewsArticle):
        """Test handling API errors."""
        mock_client = AsyncMock()
        mock_client.messages.create = AsyncMock(side_effect=Exception("API Error"))

        with patch.object(analyzer, "_get_anthropic_client", return_value=mock_client):
            result = await analyzer.analyze(sample_article)

        assert result is None

    @pytest.mark.asyncio
    async def test_analyze_invalid_sentiment(
        self, analyzer, sample_article: NewsArticle
    ):
        """Test handling invalid sentiment value."""
        response_text = json.dumps(
            {
                "sentiment": "invalid",
                "confidence": 0.8,
                "affected_symbols": ["BTC/USD"],
                "reasoning": "Some news",
            }
        )
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.content = [MagicMock(text=response_text)]
        mock_client.messages.create = AsyncMock(return_value=mock_response)

        with patch.object(analyzer, "_get_anthropic_client", return_value=mock_client):
            result = await analyzer.analyze(sample_article)

        assert result is not None
        assert result.sentiment == "neutral"

    @pytest.mark.asyncio
    async def test_openai_provider(self, sample_article: NewsArticle):
        """Test using OpenAI provider."""
        analyzer = SentimentAnalyzer(
            provider="openai",
            api_key="test-key",
            model="gpt-4",
            allowed_symbols=["BTC/USD"],
        )

        response_text = json.dumps(
            {
                "sentiment": "bullish",
                "confidence": 0.8,
                "affected_symbols": ["BTC/USD"],
                "reasoning": "Positive news",
            }
        )

        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content=response_text))]
        mock_client.chat.completions.create = AsyncMock(return_value=mock_response)

        with patch.object(analyzer, "_get_openai_client", return_value=mock_client):
            result = await analyzer.analyze(sample_article)

        assert result is not None
        assert result.sentiment == "bullish"
