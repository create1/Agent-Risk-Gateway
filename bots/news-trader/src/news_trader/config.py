"""Configuration for the news trader bot."""

from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """News trader configuration."""

    model_config = SettingsConfigDict(
        env_prefix="NEWS_TRADER_",
        env_file=".env",
        env_file_encoding="utf-8",
    )

    cryptopanic_api_key: SecretStr | None = Field(
        default=None,
        description="API key for CryptoPanic news feed",
    )

    llm_provider: Literal["anthropic", "openai"] = Field(
        default="anthropic",
        description="LLM provider for sentiment analysis",
    )
    anthropic_api_key: SecretStr | None = Field(
        default=None,
        description="Anthropic API key (required if llm_provider=anthropic)",
    )
    openai_api_key: SecretStr | None = Field(
        default=None,
        description="OpenAI API key (required if llm_provider=openai)",
    )
    llm_model: str = Field(
        default="claude-sonnet-4-20250514",
        description="Model to use for sentiment analysis",
    )

    gateway_url: str = Field(
        default="http://127.0.0.1:8000",
        description="URL of the Agent Risk Gateway",
    )
    agent_token: SecretStr = Field(
        ...,
        description="Agent token for gateway authentication",
    )

    symbols: list[str] = Field(
        default=["BTC/USD", "ETH/USD"],
        description="Trading symbols to monitor",
    )

    poll_interval_seconds: float = Field(
        default=30.0,
        ge=5.0,
        description="Polling interval for news sources",
    )

    confidence_threshold_buy: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description="Minimum confidence for buy signal",
    )
    confidence_threshold_sell: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description="Minimum confidence for sell signal",
    )

    base_position_size_usd: float = Field(
        default=100.0,
        gt=0.0,
        description="Base position size in USD",
    )
    max_position_size_usd: float = Field(
        default=500.0,
        gt=0.0,
        description="Maximum position size in USD",
    )

    cooldown_seconds: float = Field(
        default=300.0,
        ge=0.0,
        description="Cooldown period per symbol after trading",
    )

    coindesk_rss_url: str = Field(
        default="https://www.coindesk.com/arc/outboundfeeds/rss/",
        description="CoinDesk RSS feed URL",
    )
    theblock_rss_url: str = Field(
        default="https://www.theblock.co/rss.xml",
        description="The Block RSS feed URL",
    )

    enable_cryptopanic: bool = Field(
        default=True,
        description="Enable CryptoPanic news source",
    )
    enable_rss: bool = Field(
        default=True,
        description="Enable RSS feeds",
    )


def get_settings() -> Settings:
    """Get application settings."""
    return Settings()
