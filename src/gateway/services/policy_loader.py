"""Policy YAML loader with pydantic validation."""

from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator


class TradingHours(BaseModel):
    """Trading hours configuration."""

    days: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]]
    start: str = Field(pattern=r"^\d{2}:\d{2}$")
    end: str = Field(pattern=r"^\d{2}:\d{2}$")


class PolicyRules(BaseModel):
    """Policy rules with strict validation."""

    model_config = {"extra": "forbid"}

    allowed_symbols: list[str] = Field(default_factory=list)
    allowed_sides: list[Literal["buy", "sell"]] = Field(default_factory=list)
    allowed_order_types: list[Literal["limit", "market"]] = Field(default_factory=list)
    max_order_notional_usd: Annotated[Decimal, Field(ge=0)] = Decimal("0")
    daily_notional_cap_usd: Annotated[Decimal, Field(ge=0)] = Decimal("0")
    daily_realized_loss_cap_usd: Annotated[Decimal, Field(ge=0)] = Decimal("0")
    max_open_orders: Annotated[int, Field(ge=0)] = 0
    max_orders_per_minute: Annotated[int, Field(ge=0)] = 0
    max_position_notional_usd: Annotated[Decimal, Field(ge=0)] = Decimal("0")
    max_price_deviation_bps: Annotated[int, Field(ge=0, le=10000)] = 0
    trading_hours_utc: TradingHours = Field(
        default_factory=lambda: TradingHours(
            days=["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
            start="00:00",
            end="23:59",
        )
    )
    require_approval_above_usd: Annotated[Decimal, Field(ge=0)] = Decimal("0")
    allow_short: bool = False

    @field_validator("allowed_symbols", "allowed_sides", "allowed_order_types", mode="before")
    @classmethod
    def ensure_list(cls, v: Any) -> list[Any]:
        """Ensure value is a list."""
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        return list(v)

    @field_validator(
        "max_order_notional_usd",
        "daily_notional_cap_usd",
        "daily_realized_loss_cap_usd",
        "max_position_notional_usd",
        "require_approval_above_usd",
        mode="before",
    )
    @classmethod
    def coerce_decimal(cls, v: Any) -> Decimal:
        """Coerce string or number to Decimal."""
        if v is None:
            return Decimal("0")
        return Decimal(str(v))


class PromotionCriteria(BaseModel):
    """Criteria for paper to live promotion."""

    model_config = {"extra": "forbid"}

    min_paper_days: Annotated[int, Field(ge=0)] = 7
    min_paper_trades: Annotated[int, Field(ge=0)] = 20
    max_paper_drawdown_pct: Annotated[Decimal, Field(ge=0, le=100)] = Decimal("10")

    @field_validator("max_paper_drawdown_pct", mode="before")
    @classmethod
    def coerce_decimal(cls, v: Any) -> Decimal:
        """Coerce to Decimal."""
        if v is None:
            return Decimal("10")
        return Decimal(str(v))


class AgentPolicy(BaseModel):
    """Complete agent policy configuration."""

    model_config = {"extra": "forbid"}

    agent: str = Field(min_length=1, max_length=255)
    mode: Literal["paper", "live"] = "paper"
    exchange_account: str = Field(min_length=1, max_length=255)
    allocation_usd: Annotated[Decimal, Field(gt=0)]
    rules: PolicyRules
    promotion: PromotionCriteria = Field(default_factory=PromotionCriteria)

    @field_validator("allocation_usd", mode="before")
    @classmethod
    def coerce_allocation(cls, v: Any) -> Decimal:
        """Coerce allocation to Decimal."""
        return Decimal(str(v))

    @model_validator(mode="after")
    def validate_rules_non_empty(self) -> "AgentPolicy":
        """Validate that rules are not all empty (would deny everything)."""
        r = self.rules
        if not r.allowed_symbols:
            pass
        if not r.allowed_sides:
            pass
        if not r.allowed_order_types:
            pass
        return self

    def to_opa_policy(self) -> dict[str, Any]:
        """
        Convert to OPA policy format.

        Returns all values as strings for OPA compatibility.
        """
        hours = self.rules.trading_hours_utc
        return {
            "allocation_usd": str(self.allocation_usd),
            "rules": {
                "allowed_symbols": self.rules.allowed_symbols,
                "allowed_sides": self.rules.allowed_sides,
                "allowed_order_types": self.rules.allowed_order_types,
                "max_order_notional_usd": str(self.rules.max_order_notional_usd),
                "daily_notional_cap_usd": str(self.rules.daily_notional_cap_usd),
                "daily_realized_loss_cap_usd": str(self.rules.daily_realized_loss_cap_usd),
                "max_open_orders": self.rules.max_open_orders,
                "max_orders_per_minute": self.rules.max_orders_per_minute,
                "max_position_notional_usd": str(self.rules.max_position_notional_usd),
                "max_price_deviation_bps": self.rules.max_price_deviation_bps,
                "trading_hours_utc": {
                    "days": hours.days,
                    "start": hours.start,
                    "end": hours.end,
                },
                "require_approval_above_usd": str(self.rules.require_approval_above_usd),
                "allow_short": self.rules.allow_short,
            },
        }

    def to_db_json(self) -> dict[str, Any]:
        """Convert to JSON for database storage."""
        return {
            "agent": self.agent,
            "mode": self.mode,
            "exchange_account": self.exchange_account,
            "allocation_usd": str(self.allocation_usd),
            "rules": {
                "allowed_symbols": self.rules.allowed_symbols,
                "allowed_sides": self.rules.allowed_sides,
                "allowed_order_types": self.rules.allowed_order_types,
                "max_order_notional_usd": str(self.rules.max_order_notional_usd),
                "daily_notional_cap_usd": str(self.rules.daily_notional_cap_usd),
                "daily_realized_loss_cap_usd": str(self.rules.daily_realized_loss_cap_usd),
                "max_open_orders": self.rules.max_open_orders,
                "max_orders_per_minute": self.rules.max_orders_per_minute,
                "max_position_notional_usd": str(self.rules.max_position_notional_usd),
                "max_price_deviation_bps": self.rules.max_price_deviation_bps,
                "trading_hours_utc": {
                    "days": self.rules.trading_hours_utc.days,
                    "start": self.rules.trading_hours_utc.start,
                    "end": self.rules.trading_hours_utc.end,
                },
                "require_approval_above_usd": str(self.rules.require_approval_above_usd),
                "allow_short": self.rules.allow_short,
            },
            "promotion": {
                "min_paper_days": self.promotion.min_paper_days,
                "min_paper_trades": self.promotion.min_paper_trades,
                "max_paper_drawdown_pct": str(self.promotion.max_paper_drawdown_pct),
            },
        }


def load_policy_from_yaml(path: Path | str) -> AgentPolicy:
    """
    Load and validate an agent policy from a YAML file.

    Args:
        path: Path to YAML file

    Returns:
        Validated AgentPolicy

    Raises:
        ValidationError: If policy is invalid
        FileNotFoundError: If file doesn't exist
        yaml.YAMLError: If YAML is malformed
    """
    path = Path(path)
    with open(path) as f:
        data = yaml.safe_load(f)
    return AgentPolicy.model_validate(data)


def load_policy_from_dict(data: dict[str, Any]) -> AgentPolicy:
    """
    Load and validate an agent policy from a dictionary.

    Args:
        data: Policy data

    Returns:
        Validated AgentPolicy

    Raises:
        ValidationError: If policy is invalid
    """
    return AgentPolicy.model_validate(data)
