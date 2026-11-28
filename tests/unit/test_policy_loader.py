"""Tests for policy YAML loader."""

from decimal import Decimal
from pathlib import Path
import tempfile

import pytest
from pydantic import ValidationError

from gateway.services.policy_loader import (
    AgentPolicy,
    PolicyRules,
    TradingHours,
    load_policy_from_yaml,
    load_policy_from_dict,
)


class TestPolicyRules:
    """Tests for PolicyRules validation."""

    def test_valid_rules(self):
        """Test valid rules are accepted."""
        rules = PolicyRules(
            allowed_symbols=["BTC/USD"],
            allowed_sides=["buy"],
            allowed_order_types=["limit"],
            max_order_notional_usd=Decimal("100"),
        )
        assert rules.allowed_symbols == ["BTC/USD"]

    def test_empty_lists_default(self):
        """Test empty lists are accepted (most restrictive)."""
        rules = PolicyRules()
        assert rules.allowed_symbols == []
        assert rules.allowed_sides == []
        assert rules.allowed_order_types == []

    def test_decimal_coercion(self):
        """Test string values are coerced to Decimal."""
        rules = PolicyRules(max_order_notional_usd="123.45")
        assert rules.max_order_notional_usd == Decimal("123.45")

    def test_invalid_side_rejected(self):
        """Test invalid sides are rejected."""
        with pytest.raises(ValidationError):
            PolicyRules(allowed_sides=["buy", "short"])

    def test_invalid_order_type_rejected(self):
        """Test invalid order types are rejected."""
        with pytest.raises(ValidationError):
            PolicyRules(allowed_order_types=["market", "stop"])


class TestTradingHours:
    """Tests for TradingHours validation."""

    def test_valid_hours(self):
        """Test valid trading hours."""
        hours = TradingHours(days=["mon", "tue"], start="09:00", end="17:00")
        assert hours.days == ["mon", "tue"]

    def test_invalid_day_rejected(self):
        """Test invalid day is rejected."""
        with pytest.raises(ValidationError):
            TradingHours(days=["monday"], start="09:00", end="17:00")

    def test_invalid_time_format_rejected(self):
        """Test invalid time format is rejected."""
        with pytest.raises(ValidationError):
            TradingHours(days=["mon"], start="9:00", end="17:00")


class TestAgentPolicy:
    """Tests for AgentPolicy validation."""

    def test_valid_policy(self):
        """Test valid policy is accepted."""
        policy = AgentPolicy(
            agent="test-bot",
            mode="paper",
            exchange_account="kraken-main",
            allocation_usd=Decimal("1000"),
            rules=PolicyRules(
                allowed_symbols=["BTC/USD"],
                allowed_sides=["buy"],
                allowed_order_types=["limit"],
            ),
        )
        assert policy.agent == "test-bot"
        assert policy.mode == "paper"

    def test_allocation_coercion(self):
        """Test allocation is coerced from string."""
        policy = AgentPolicy(
            agent="test",
            exchange_account="test",
            allocation_usd="5000",
            rules=PolicyRules(),
        )
        assert policy.allocation_usd == Decimal("5000")

    def test_zero_allocation_rejected(self):
        """Test zero allocation is rejected."""
        with pytest.raises(ValidationError):
            AgentPolicy(
                agent="test",
                exchange_account="test",
                allocation_usd="0",
                rules=PolicyRules(),
            )

    def test_extra_fields_rejected(self):
        """Test extra fields are rejected."""
        with pytest.raises(ValidationError):
            AgentPolicy(
                agent="test",
                exchange_account="test",
                allocation_usd="1000",
                rules=PolicyRules(),
                unknown_field="value",
            )

    def test_to_opa_policy(self):
        """Test conversion to OPA format."""
        policy = AgentPolicy(
            agent="test",
            exchange_account="test",
            allocation_usd="1000",
            rules=PolicyRules(
                allowed_symbols=["BTC/USD"],
                max_order_notional_usd="100",
            ),
        )
        opa = policy.to_opa_policy()
        assert opa["allocation_usd"] == "1000"
        assert opa["rules"]["allowed_symbols"] == ["BTC/USD"]
        assert opa["rules"]["max_order_notional_usd"] == "100"


class TestLoadPolicyFromYaml:
    """Tests for YAML loading."""

    def test_load_valid_yaml(self):
        """Test loading a valid YAML file."""
        yaml_content = """
agent: test-bot
mode: paper
exchange_account: kraken-main
allocation_usd: "1000"
rules:
  allowed_symbols: ["BTC/USD"]
  allowed_sides: ["buy", "sell"]
  allowed_order_types: ["limit"]
  max_order_notional_usd: "100"
  daily_notional_cap_usd: "500"
  daily_realized_loss_cap_usd: "50"
  max_open_orders: 3
  max_orders_per_minute: 5
  max_position_notional_usd: "300"
  max_price_deviation_bps: 100
  trading_hours_utc:
    days: [mon, tue, wed, thu, fri]
    start: "09:00"
    end: "17:00"
  require_approval_above_usd: "75"
  allow_short: false
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            f.write(yaml_content)
            f.flush()

            policy = load_policy_from_yaml(f.name)
            assert policy.agent == "test-bot"
            assert policy.allocation_usd == Decimal("1000")

    def test_load_missing_file(self):
        """Test loading non-existent file raises error."""
        with pytest.raises(FileNotFoundError):
            load_policy_from_yaml("/nonexistent/path.yaml")


class TestLoadPolicyFromDict:
    """Tests for dict loading."""

    def test_load_valid_dict(self):
        """Test loading from dictionary."""
        data = {
            "agent": "test",
            "exchange_account": "test",
            "allocation_usd": "1000",
            "rules": {
                "allowed_symbols": ["BTC/USD"],
            },
        }
        policy = load_policy_from_dict(data)
        assert policy.agent == "test"

    def test_load_invalid_dict(self):
        """Test loading invalid dict raises error."""
        with pytest.raises(ValidationError):
            load_policy_from_dict({"agent": ""})
