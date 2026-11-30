"""LLM-based sentiment analysis."""

import json
from dataclasses import dataclass
from typing import Literal

import structlog

from news_trader.news.sources import NewsArticle

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class SentimentResult:
    """Result of sentiment analysis."""

    sentiment: Literal["bullish", "bearish", "neutral"]
    confidence: float
    affected_symbols: list[str]
    reasoning: str


SENTIMENT_PROMPT = """Analyze the following crypto news headline for trading signals.

Headline: {title}
{summary_section}

Respond with a JSON object containing:
1. "sentiment": one of "bullish", "bearish", or "neutral"
2. "confidence": a float between 0.0 and 1.0 indicating how confident you are
3. "affected_symbols": a list of trading symbols affected (e.g., ["BTC/USD", "ETH/USD"])
4. "reasoning": a brief explanation (1-2 sentences)

Consider:
- Regulatory news (bearish if restrictive, bullish if supportive)
- Adoption news (institutional buying, partnerships = bullish)
- Security breaches, hacks = bearish
- Technical upgrades, protocol improvements = bullish
- Market manipulation allegations = bearish
- ETF approvals/rejections
- Macroeconomic factors affecting crypto

Only mark as bullish/bearish with high confidence if the signal is clear.
When in doubt, mark as neutral.

Only include symbols from this list: {symbols}

Respond with ONLY the JSON object, no other text."""


class SentimentAnalyzer:
    """Analyzes news sentiment using LLM."""

    def __init__(
        self,
        provider: Literal["anthropic", "openai"],
        api_key: str,
        model: str,
        allowed_symbols: list[str],
    ):
        self._provider = provider
        self._api_key = api_key
        self._model = model
        self._allowed_symbols = allowed_symbols
        self._client: object | None = None

    async def _get_anthropic_client(self):
        """Get or create Anthropic client."""
        if self._client is None:
            import anthropic

            self._client = anthropic.AsyncAnthropic(api_key=self._api_key)
        return self._client

    async def _get_openai_client(self):
        """Get or create OpenAI client."""
        if self._client is None:
            import openai

            self._client = openai.AsyncOpenAI(api_key=self._api_key)
        return self._client

    async def analyze(self, article: NewsArticle) -> SentimentResult | None:
        """Analyze sentiment of a news article."""
        summary_section = ""
        if article.summary:
            summary_section = f"Summary: {article.summary[:300]}"

        prompt = SENTIMENT_PROMPT.format(
            title=article.title,
            summary_section=summary_section,
            symbols=", ".join(self._allowed_symbols),
        )

        try:
            if self._provider == "anthropic":
                response_text = await self._call_anthropic(prompt)
            else:
                response_text = await self._call_openai(prompt)

            return self._parse_response(response_text, article)

        except Exception as e:
            logger.exception(
                "sentiment_analysis_failed",
                article_id=article.id,
                error=str(e),
            )
            return None

    async def _call_anthropic(self, prompt: str) -> str:
        """Call Anthropic API."""
        client = await self._get_anthropic_client()
        response = await client.messages.create(
            model=self._model,
            max_tokens=500,
            messages=[{"role": "user", "content": prompt}],
        )
        return response.content[0].text

    async def _call_openai(self, prompt: str) -> str:
        """Call OpenAI API."""
        client = await self._get_openai_client()
        response = await client.chat.completions.create(
            model=self._model,
            max_tokens=500,
            messages=[{"role": "user", "content": prompt}],
        )
        return response.choices[0].message.content or ""

    def _parse_response(
        self, response_text: str, article: NewsArticle
    ) -> SentimentResult | None:
        """Parse LLM response into SentimentResult."""
        try:
            text = response_text.strip()
            if text.startswith("```"):
                text = text.split("```")[1]
                if text.startswith("json"):
                    text = text[4:]
            text = text.strip()

            data = json.loads(text)

            sentiment = data.get("sentiment", "neutral")
            if sentiment not in ("bullish", "bearish", "neutral"):
                sentiment = "neutral"

            confidence = float(data.get("confidence", 0.5))
            confidence = max(0.0, min(1.0, confidence))

            affected = data.get("affected_symbols", [])
            affected_symbols = [
                s for s in affected if s in self._allowed_symbols
            ]

            if not affected_symbols and article.currencies:
                for curr in article.currencies:
                    symbol = f"{curr}/USD"
                    if symbol in self._allowed_symbols:
                        affected_symbols.append(symbol)

            reasoning = data.get("reasoning", "")

            result = SentimentResult(
                sentiment=sentiment,
                confidence=confidence,
                affected_symbols=affected_symbols,
                reasoning=reasoning[:200],
            )

            logger.info(
                "sentiment_analyzed",
                article_id=article.id,
                sentiment=result.sentiment,
                confidence=result.confidence,
                affected_symbols=result.affected_symbols,
            )

            return result

        except (json.JSONDecodeError, KeyError, TypeError) as e:
            logger.warning(
                "sentiment_parse_failed",
                article_id=article.id,
                error=str(e),
                response_text=response_text[:100],
            )
            return None

    async def close(self) -> None:
        """Close the client."""
        if self._client is not None:
            if hasattr(self._client, "close"):
                await self._client.close()
            self._client = None
