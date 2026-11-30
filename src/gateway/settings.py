"""Gateway configuration using pydantic-settings."""

from decimal import Decimal
from enum import Enum
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class SecretsProvider(str, Enum):
    """Supported secrets providers."""

    OPENBAO = "openbao"
    FILE = "file"


class LogLevel(str, Enum):
    """Log levels."""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class Settings(BaseSettings):
    """Gateway configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # Compose and .env also set values that are not gateway settings
        # (for example POSTGRES_PASSWORD). Ignore those so startup does not
        # fail, and do not bind them onto this model.
        extra="ignore",
    )

    # Database
    database_url: str = Field(
        default="postgresql+asyncpg://gateway:gateway_dev@localhost:5432/gateway",
        description="PostgreSQL connection URL (must use asyncpg driver)",
    )

    # Redis
    redis_url: str = Field(
        default="redis://localhost:6379/0",
        description="Redis connection URL",
    )

    # OPA
    opa_url: str = Field(
        default="http://localhost:8181",
        description="OPA server URL",
    )
    opa_timeout_ms: int = Field(
        default=200,
        ge=50,
        le=5000,
        description="OPA request timeout in milliseconds",
    )

    # Secrets
    secrets_provider: SecretsProvider = Field(
        default=SecretsProvider.FILE,
        description="Secrets provider: openbao or file",
    )
    secrets_file_path: str = Field(
        default="secrets/secrets.enc",
        description="Path to encrypted secrets file (file provider only)",
    )
    secrets_file_key: str = Field(
        default="",
        description="Encryption key for file secrets (hex-encoded, 32 bytes)",
    )
    allow_file_secrets_live: bool = Field(
        default=False,
        description="Allow file secrets provider with live trading (NOT RECOMMENDED)",
    )

    # OpenBao
    openbao_addr: str = Field(
        default="http://localhost:8200",
        description="OpenBao server address",
    )
    openbao_role_id: str = Field(
        default="",
        description="OpenBao AppRole role ID",
    )
    openbao_secret_id: str = Field(
        default="",
        description="OpenBao AppRole secret ID",
    )

    # Server
    host: str = Field(default="127.0.0.1", description="Server bind address")
    port: int = Field(default=8000, ge=1, le=65535, description="Server port")
    allow_remote: bool = Field(
        default=False,
        description="Allow binding to non-localhost (requires OAuth)",
    )

    # Logging
    log_level: LogLevel = Field(default=LogLevel.INFO)
    log_json: bool = Field(default=True, description="Output logs as JSON")

    # Paper trading
    paper_slippage_bps: Annotated[int, Field(ge=0, le=1000)] = 5
    paper_taker_fee_bps: Annotated[int, Field(ge=0, le=100)] = 10
    paper_maker_fee_bps: Annotated[int, Field(ge=0, le=100)] = 5

    # Rate limits
    global_orders_per_minute: int = Field(default=60, ge=1, le=1000)

    # Approval expiry
    approval_expiry_minutes: int = Field(default=10, ge=1, le=60)

    # Reconciler
    reconciler_interval_seconds: Decimal = Field(
        default=Decimal("2"),
        ge=Decimal("0.5"),
        le=Decimal("60"),
    )

    # USD equivalents (stablecoins that count as 1:1 USD)
    usd_equivalents: list[str] = Field(
        default=["USD", "USDT", "USDC", "BUSD", "DAI", "TUSD", "USDP"],
    )

    # OAuth 2.1 (for remote MCP/REST)
    oauth_enabled: bool = Field(
        default=False,
        description="Enable OAuth 2.1 JWT validation for remote endpoints",
    )
    oauth_issuer: str = Field(
        default="",
        description="Expected JWT issuer (iss claim)",
    )
    oauth_audience: str = Field(
        default="",
        description="Expected JWT audience (aud claim)",
    )
    oauth_jwks_uri: str = Field(
        default="",
        description="JWKS URI for public key retrieval",
    )
    oauth_required_scopes: list[str] = Field(
        default_factory=list,
        description="Required OAuth scopes for access",
    )

    # Webhooks
    webhook_timeout_seconds: int = Field(
        default=10,
        ge=1,
        le=60,
        description="Webhook HTTP request timeout in seconds",
    )
    webhook_retry_count: int = Field(
        default=3,
        ge=0,
        le=10,
        description="Number of webhook retry attempts on failure",
    )

    # Usage Statistics (opt-in, anonymous counts only)
    usage_stats_enabled: bool = Field(
        default=False,
        description=(
            "Enable anonymous usage statistics (opt-in). "
            "Collects counts only: orders checked, denials by code. "
            "No symbols, amounts, or keys are collected."
        ),
    )

    # Feedback
    feedback_url: str = Field(
        default="https://github.com/create1/Agent-Risk-Gateway/issues",
        description="URL for user feedback and bug reports",
    )

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, v: str) -> str:
        """Ensure database URL uses asyncpg driver."""
        if not v.startswith("postgresql+asyncpg://"):
            raise ValueError("database_url must use postgresql+asyncpg:// driver")
        return v

    @field_validator("secrets_file_key")
    @classmethod
    def validate_secrets_file_key(cls, v: str) -> str:
        """Validate secrets file key format if provided."""
        if v and len(v) != 64:
            raise ValueError("secrets_file_key must be 64 hex characters (32 bytes)")
        if v:
            try:
                bytes.fromhex(v)
            except ValueError as e:
                raise ValueError("secrets_file_key must be valid hex") from e
        return v


def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
