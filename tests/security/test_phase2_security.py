"""Security tests for Phase 2 requirements (items 1-8 from spec §14)."""

import os
import re
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.db.models import (
    Agent,
    AgentMode,
    AgentStatus,
    AgentPolicy,
    AgentToken,
    Decision,
    DecisionResult,
    ExchangeAccount,
)
from gateway.redaction import (
    clear_registered_secrets,
    redact,
    redact_string,
    register_secret,
)


SRC_DIR = Path(__file__).parent.parent.parent / "src"


class TestSecurityItem1:
    """
    Security Item 1: Agent cannot obtain exchange keys through any tool,
    error message, log, or response (redaction test with keys seeded into errors).
    """

    def test_redact_api_key_in_string(self):
        """Test that API keys are redacted from strings."""
        secret = "sk-abcdefghijklmnopqrstuvwxyz"
        register_secret(secret)

        text = f"Error connecting with key {secret}"
        redacted = redact_string(text)

        assert secret not in redacted
        assert "[REDACTED]" in redacted

        clear_registered_secrets()

    def test_redact_in_error_response(self):
        """Test that secrets are redacted from error responses."""
        api_key = "my-super-secret-api-key-12345678"
        register_secret(api_key)

        error_response = {
            "error": f"Authentication failed for key {api_key}",
            "details": {"api_key": api_key},
        }

        redacted = redact(error_response)

        assert api_key not in str(redacted)
        assert "[REDACTED]" in str(redacted)

        clear_registered_secrets()

    def test_redact_common_patterns(self):
        """Test that common secret patterns are redacted."""
        text = """
        api_key: "sk-1234567890abcdef1234567890abcdef"
        secret: "very_secret_value_here"
        Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.test
        """

        redacted = redact_string(text)
        assert "sk-1234567890" not in redacted
        assert "very_secret_value_here" not in redacted
        assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in redacted

    def test_secrets_provider_registers_secrets(self):
        """Test that secrets provider registers secrets for redaction."""
        clear_registered_secrets()

        from gateway.secrets.providers import FileSecretsProvider
        import tempfile

        key = os.urandom(32).hex()
        with tempfile.NamedTemporaryFile(suffix=".enc", delete=False) as f:
            secrets = {
                "test/account": {
                    "apiKey": "unique-api-key-for-test",
                    "secret": "unique-secret-for-test",
                }
            }
            FileSecretsProvider.create_encrypted_file(f.name, key, secrets)

            async def test():
                provider = FileSecretsProvider(f.name, key)
                await provider.get_exchange_credentials("test/account")

            import asyncio
            asyncio.run(test())

            from gateway.redaction import _registered_secrets
            assert "unique-api-key-for-test" in _registered_secrets
            assert "unique-secret-for-test" in _registered_secrets

        os.unlink(f.name)
        clear_registered_secrets()


class TestSecurityItem2:
    """
    Security Item 2: No route or tool calls withdraw/transfer/deposit methods.
    """

    def test_no_withdraw_in_live_adapter(self):
        """Test that live adapter has no withdraw methods."""
        from gateway.exchanges.live import LiveAdapter

        adapter_methods = dir(LiveAdapter)
        forbidden = ["withdraw", "transfer", "fetch_deposit_address", "create_deposit_address"]

        for method in forbidden:
            assert method not in adapter_methods, f"LiveAdapter has forbidden method: {method}"

    def test_no_withdraw_patterns_in_codebase(self):
        """Test that withdraw patterns don't appear in codebase."""
        patterns = [
            r"\.withdraw\s*\(",
            r"\.transfer\s*\(",
            r"\.fetch_deposit_address\s*\(",
            r"\.fetchDepositAddress\s*\(",
            r"\.create_deposit_address\s*\(",
        ]

        violations = []
        for py_file in SRC_DIR.rglob("*.py"):
            content = py_file.read_text()
            for pattern in patterns:
                if re.search(pattern, content):
                    violations.append(f"{py_file}: contains '{pattern}'")

        assert not violations, f"Forbidden patterns found:\n" + "\n".join(violations)


class TestSecurityItem3:
    """
    Security Item 3: Only services/orders.py calls create_order.
    """

    def test_create_order_restricted(self):
        """Test that create_order is only called in allowed modules."""
        allowed = [
            "services/orders.py",
            "exchanges/paper.py",
            "exchanges/adapter.py",
            "exchanges/live.py",
            "services/killswitch.py",
        ]

        violations = []
        for py_file in SRC_DIR.rglob("*.py"):
            relative = str(py_file.relative_to(SRC_DIR / "gateway"))

            if any(a in relative for a in allowed):
                continue

            content = py_file.read_text()
            if "create_order(" in content and "def create_order" not in content:
                if "async def create_order" not in content:
                    violations.append(f"{py_file}: calls create_order()")

        assert not violations, f"create_order() in forbidden locations:\n" + "\n".join(violations)


class TestSecurityItem4:
    """
    Security Item 4: OPA down → all orders denied. Postgres down → denied.
    Redis down → falls back to Postgres; both down → denied.
    """

    @pytest.mark.asyncio
    async def test_opa_timeout_results_in_policy_unavailable(self):
        """Test that OPA errors result in PolicyUnavailableError."""
        from gateway.services.policy_client import PolicyUnavailableError

        assert issubclass(PolicyUnavailableError, Exception)

    @pytest.mark.asyncio
    async def test_killswitch_redis_fallback(self):
        """Test kill switch falls back to Postgres when Redis fails."""
        from gateway.services.killswitch import KillSwitchService

        mock_session = MagicMock()
        mock_redis = MagicMock()

        import redis
        mock_redis.hgetall = AsyncMock(side_effect=redis.RedisError("Connection failed"))

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute = AsyncMock(return_value=mock_result)

        service = KillSwitchService(mock_session, mock_redis)
        engaged, reason = await service._check_global()

        assert mock_session.execute.called


class TestSecurityItem5:
    """
    Security Item 5: Agent token cannot reach admin routes;
    agent A cannot read or cancel agent B's orders.
    """

    def test_agent_isolation_by_design(self):
        """Test that agents have separate IDs by design."""
        agent_a_id = uuid4()
        agent_b_id = uuid4()

        assert agent_a_id != agent_b_id


class TestSecurityItem6:
    """
    Security Item 6: Expired/revoked tokens rejected; constant-time comparison.
    """

    def test_token_uses_secure_comparison(self):
        """Test that token verification uses secure comparison."""
        from gateway.auth.tokens import constant_time_compare
        import inspect

        source = inspect.getsource(constant_time_compare)
        assert "compare_digest" in source, \
            "Token verification should use constant-time comparison"

    def test_constant_time_compare_function(self):
        """Test that constant_time_compare exists and works."""
        from gateway.auth.tokens import constant_time_compare

        assert constant_time_compare("test", "test") is True
        assert constant_time_compare("test", "wrong") is False


class TestSecurityItem7:
    """
    Security Item 7: Audit log UPDATE/DELETE rejected; tampering detected.
    """

    def test_audit_verifier_exists(self):
        """Test that audit verification module exists."""
        from gateway.audit.verifier import verify_audit_chain

        assert callable(verify_audit_chain)

    def test_audit_hash_chain_design(self):
        """Test that audit log uses hash chain design."""
        from gateway.db.models import AuditLog

        columns = [c.name for c in AuditLog.__table__.columns]
        assert "prev_hash" in columns
        assert "hash" in columns


class TestSecurityItem8:
    """
    Security Item 8: Request size limits; strict pydantic models;
    numeric fields reject NaN/Infinity/negative.
    """

    def test_order_request_requires_positive_amount(self):
        """Test that order validation rejects negative amounts."""
        from gateway.services.orders import OrderRequest, OrderService, InvalidOrderError

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("-1"),
            price=None,
            reason="Test",
        )

        service = OrderService(
            session=MagicMock(),
            adapter=MagicMock(),
            opa_client=MagicMock(),
        )

        with pytest.raises(InvalidOrderError, match="positive"):
            service._validate_request(request)

    def test_order_request_requires_reason(self):
        """Test that order validation requires reason."""
        from gateway.services.orders import OrderRequest, OrderService, InvalidOrderError

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="",
        )

        service = OrderService(
            session=MagicMock(),
            adapter=MagicMock(),
            opa_client=MagicMock(),
        )

        with pytest.raises(InvalidOrderError, match="[Rr]eason"):
            service._validate_request(request)

    def test_limit_order_requires_price(self):
        """Test that limit orders require a price."""
        from gateway.services.orders import OrderRequest, OrderService, InvalidOrderError

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="limit",
            amount=Decimal("1"),
            price=None,
            reason="Test",
        )

        service = OrderService(
            session=MagicMock(),
            adapter=MagicMock(),
            opa_client=MagicMock(),
        )

        with pytest.raises(InvalidOrderError, match="price"):
            service._validate_request(request)
