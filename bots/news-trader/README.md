# News Trader Bot

A news-driven crypto trading bot that connects to the Agent Risk Gateway. It monitors crypto news sources, uses LLM-based sentiment analysis to classify news, and places trades through the gateway.

## Features

- **Multi-source news ingestion**: CryptoPanic API, CoinDesk RSS, The Block RSS
- **LLM sentiment analysis**: Classifies news as bullish/bearish/neutral with confidence scores
- **Smart trading logic**: Maps sentiment + confidence to trade decisions with position sizing
- **Gateway integration**: Places orders through the Agent Risk Gateway's HTTP API
- **Deduplication**: Avoids trading on the same news twice
- **Cooldown periods**: Prevents overtrading on the same symbol

## Installation

```bash
cd bots/news-trader
pip install -e ".[dev]"
```

## Configuration

The bot is configured via environment variables or a `.env` file:

### Required

| Variable | Description |
|----------|-------------|
| `NEWS_TRADER_AGENT_TOKEN` | Agent token for gateway authentication |

### News Sources

| Variable | Default | Description |
|----------|---------|-------------|
| `NEWS_TRADER_CRYPTOPANIC_API_KEY` | - | CryptoPanic API key (optional) |
| `NEWS_TRADER_ENABLE_CRYPTOPANIC` | `true` | Enable CryptoPanic source |
| `NEWS_TRADER_ENABLE_RSS` | `true` | Enable RSS feeds |
| `NEWS_TRADER_COINDESK_RSS_URL` | CoinDesk URL | CoinDesk RSS feed URL |
| `NEWS_TRADER_THEBLOCK_RSS_URL` | The Block URL | The Block RSS feed URL |

### LLM Settings

| Variable | Default | Description |
|----------|---------|-------------|
| `NEWS_TRADER_LLM_PROVIDER` | `anthropic` | LLM provider (`anthropic` or `openai`) |
| `NEWS_TRADER_ANTHROPIC_API_KEY` | - | Anthropic API key |
| `NEWS_TRADER_OPENAI_API_KEY` | - | OpenAI API key |
| `NEWS_TRADER_LLM_MODEL` | `claude-sonnet-4-20250514` | Model for sentiment analysis |

### Trading Settings

| Variable | Default | Description |
|----------|---------|-------------|
| `NEWS_TRADER_GATEWAY_URL` | `http://127.0.0.1:8000` | Gateway URL |
| `NEWS_TRADER_SYMBOLS` | `["BTC/USD", "ETH/USD"]` | Symbols to trade (JSON array) |
| `NEWS_TRADER_POLL_INTERVAL_SECONDS` | `30.0` | News polling interval |
| `NEWS_TRADER_CONFIDENCE_THRESHOLD_BUY` | `0.7` | Minimum confidence for buy |
| `NEWS_TRADER_CONFIDENCE_THRESHOLD_SELL` | `0.7` | Minimum confidence for sell |
| `NEWS_TRADER_BASE_POSITION_SIZE_USD` | `100.0` | Base position size in USD |
| `NEWS_TRADER_MAX_POSITION_SIZE_USD` | `500.0` | Maximum position size in USD |
| `NEWS_TRADER_COOLDOWN_SECONDS` | `300.0` | Cooldown per symbol after trade |

## Running

### Prerequisites

1. Start the Agent Risk Gateway:
   ```bash
   cd /path/to/Agent-Risk-Gateway
   docker compose up -d
   ```

2. Create an agent and get a token:
   ```bash
   gw agent create news-trader --mode paper
   gw token create news-trader
   ```

### Start the bot

```bash
# Set required environment variables
export NEWS_TRADER_AGENT_TOKEN="your-token-here"
export NEWS_TRADER_ANTHROPIC_API_KEY="your-anthropic-key"

# Optional: Create a .env file instead
cat > .env << EOF
NEWS_TRADER_AGENT_TOKEN=your-token-here
NEWS_TRADER_ANTHROPIC_API_KEY=your-anthropic-key
EOF

# Run the bot
news-trader
```

### Paper mode

The bot starts in **paper mode** by default. The gateway enforces this via policy - all trades are simulated.

To verify the mode:
```bash
# Check agent status via gateway
curl -H "Authorization: Bearer $NEWS_TRADER_AGENT_TOKEN" \
  http://localhost:8000/v1/agent/tools/get_status
```

## How it works

### 1. News Ingestion

The bot polls multiple news sources at a configurable interval:

- **CryptoPanic**: Aggregated crypto news with sentiment tags
- **CoinDesk RSS**: Major crypto news outlet
- **The Block RSS**: Institutional crypto news

Articles are deduplicated based on title similarity to avoid processing the same news from multiple sources.

### 2. Sentiment Analysis

Each news article is analyzed using an LLM (Claude or GPT). The prompt extracts:

- **Sentiment**: bullish, bearish, or neutral
- **Confidence**: 0.0 to 1.0
- **Affected symbols**: Which coins are impacted
- **Reasoning**: Brief explanation

The LLM is prompted to be conservative - when in doubt, return neutral.

### 3. Trading Logic

Trade signals are generated based on sentiment and confidence:

```
bullish + confidence >= 0.7 → BUY
bearish + confidence >= 0.7 → SELL
neutral or low confidence → NO ACTION
```

Position size scales with confidence:
- Base size (confidence = 0.7): $100
- Max size (confidence = 1.0): $500

Each symbol has a cooldown period after trading to prevent overtrading on the same news.

### 4. Order Execution

Orders are placed through the gateway's HTTP API:

```python
{
    "symbol": "BTC/USD",
    "side": "buy",
    "type": "market",
    "amount": "0.002",
    "reason": "[BULLISH 90%] Bitcoin ETF approved by SEC"
}
```

The gateway enforces all risk policies:
- Maximum order size
- Daily notional limits
- Allowed symbols
- Position limits

## Development

### Run tests

```bash
pytest
```

### Run with coverage

```bash
pytest --cov=news_trader --cov-report=term-missing
```

### Type checking

```bash
mypy src/news_trader
```

### Linting

```bash
ruff check src/news_trader tests
ruff format src/news_trader tests
```

## Architecture

```
news-trader/
├── src/news_trader/
│   ├── config.py          # Pydantic settings
│   ├── main.py             # Entry point and bot loop
│   ├── news/
│   │   ├── sources.py      # NewsSource implementations
│   │   └── aggregator.py   # Multi-source aggregation
│   ├── sentiment/
│   │   └── analyzer.py     # LLM sentiment analysis
│   └── trading/
│       ├── gateway_client.py  # Gateway HTTP client
│       └── strategy.py        # Trading logic
└── tests/
    ├── conftest.py         # Test fixtures
    ├── test_news_sources.py
    ├── test_sentiment.py
    ├── test_trading.py
    └── test_gateway_client.py
```

## Safety Features

1. **Paper mode by default**: Gateway enforces paper trading until promoted
2. **Conservative sentiment**: LLM is prompted to default to neutral when uncertain
3. **Confidence thresholds**: Only trades on high-confidence signals
4. **Cooldown periods**: Prevents overtrading
5. **Gateway policy enforcement**: All risk limits enforced server-side
6. **Fail closed**: API errors result in no trade, not a default action

## Extending

### Adding a news source

Implement the `NewsSource` abstract class:

```python
class MyNewsSource(NewsSource):
    @property
    def name(self) -> str:
        return "my-source"

    async def fetch_articles(self) -> list[NewsArticle]:
        # Fetch and parse articles
        ...
```

### Custom trading logic

Subclass `TradingStrategy` to implement custom signal evaluation:

```python
class MyStrategy(TradingStrategy):
    def evaluate_signal(
        self,
        article: NewsArticle,
        sentiment: SentimentResult,
    ) -> TradeSignal | None:
        # Custom logic
        ...
```
