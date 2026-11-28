"""Tests for agent token authentication.

NOTE: Database tests require PostgreSQL because they use ARRAY types.
They are skipped when running against SQLite.
"""

from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

from gateway.auth.tokens import (
    generate_token,
    create_token,
    validate_token,
    revoke_token,
    TOKEN_PREFIX,
)
from gateway.db.models import Agent, AgentMode, AgentStatus, AgentToken


def _using_sqlite():
    try:
        from gateway.db.session import DATABASE_URL
        return "sqlite" in DATABASE_URL
    except Exception:
        return True


class TestGenerateToken:
    """Tests for token generation."""

    def test_token_has_prefix(self):
        """Generated token should have correct prefix."""
        full_token, _, _ = generate_token()
        assert full_token.startswith(TOKEN_PREFIX)

    def test_prefix_is_8_chars(self):
        """Prefix should be 8 characters."""
        _, _, prefix = generate_token()
        assert len(prefix) == 8

    def test_tokens_are_unique(self):
        """Generated tokens should be unique."""
        tokens = [generate_token()[0] for _ in range(100)]
        assert len(set(tokens)) == 100


@pytest.mark.skipif(_using_sqlite(), reason="ARRAY type requires PostgreSQL")
class TestCreateToken:
    """Tests for token creation."""

    @pytest.mark.asyncio
    async def test_create_token(self, db_session, test_agent):
        """Should create a valid token."""
        full_token, token_record = await create_token(
            db_session,
            test_agent.id,
            ["read", "trade"],
            expiry_days=30,
        )
        await db_session.commit()

        assert full_token.startswith(TOKEN_PREFIX)
        assert token_record.agent_id == test_agent.id
        assert "read" in token_record.scopes
        assert "trade" in token_record.scopes
        assert token_record.expires_at > datetime.now(timezone.utc)

    @pytest.mark.asyncio
    async def test_token_expires_correctly(self, db_session, test_agent):
        """Token should expire after specified days."""
        _, token_record = await create_token(
            db_session,
            test_agent.id,
            ["read"],
            expiry_days=7,
        )
        await db_session.commit()

        expected = datetime.now(timezone.utc) + timedelta(days=7)
        diff = abs((token_record.expires_at - expected).total_seconds())
        assert diff < 60


@pytest.mark.skipif(_using_sqlite(), reason="ARRAY type requires PostgreSQL")
class TestValidateToken:
    """Tests for token validation."""

    @pytest.mark.asyncio
    async def test_valid_token(self, db_session, test_agent):
        """Valid token should return TokenInfo."""
        full_token, _ = await create_token(
            db_session,
            test_agent.id,
            ["read", "trade"],
        )
        await db_session.commit()

        token_info = await validate_token(db_session, full_token)
        assert token_info is not None
        assert token_info.agent_id == test_agent.id
        assert token_info.agent_name == "test-agent"

    @pytest.mark.asyncio
    async def test_invalid_token(self, db_session):
        """Invalid token should return None."""
        result = await validate_token(db_session, "gw_invalidtoken123")
        assert result is None

    @pytest.mark.asyncio
    async def test_wrong_prefix(self, db_session):
        """Token with wrong prefix should return None."""
        result = await validate_token(db_session, "wrong_prefix123")
        assert result is None

    @pytest.mark.asyncio
    async def test_expired_token(self, db_session, test_agent):
        """Expired token should return None."""
        full_token, token_record = await create_token(
            db_session,
            test_agent.id,
            ["read"],
            expiry_days=1,
        )
        token_record.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
        await db_session.commit()

        result = await validate_token(db_session, full_token)
        assert result is None

    @pytest.mark.asyncio
    async def test_revoked_token(self, db_session, test_agent):
        """Revoked token should return None."""
        full_token, token_record = await create_token(
            db_session,
            test_agent.id,
            ["read"],
        )
        token_record.revoked_at = datetime.now(timezone.utc)
        await db_session.commit()

        result = await validate_token(db_session, full_token)
        assert result is None

    @pytest.mark.asyncio
    async def test_scope_check(self, db_session, test_agent):
        """Scope check should enforce required scope."""
        full_token, _ = await create_token(
            db_session,
            test_agent.id,
            ["read"],
        )
        await db_session.commit()

        result = await validate_token(db_session, full_token, required_scope="trade")
        assert result is None

        result = await validate_token(db_session, full_token, required_scope="read")
        assert result is not None


@pytest.mark.skipif(_using_sqlite(), reason="ARRAY type requires PostgreSQL")
class TestRevokeToken:
    """Tests for token revocation."""

    @pytest.mark.asyncio
    async def test_revoke_token(self, db_session, test_agent):
        """Should revoke a valid token."""
        _, token_record = await create_token(
            db_session,
            test_agent.id,
            ["read"],
        )
        await db_session.commit()

        result = await revoke_token(db_session, token_record.id)
        await db_session.commit()

        assert result is True
        await db_session.refresh(token_record)
        assert token_record.revoked_at is not None

    @pytest.mark.asyncio
    async def test_revoke_already_revoked(self, db_session, test_agent):
        """Should return False for already revoked token."""
        _, token_record = await create_token(
            db_session,
            test_agent.id,
            ["read"],
        )
        token_record.revoked_at = datetime.now(timezone.utc)
        await db_session.commit()

        result = await revoke_token(db_session, token_record.id)
        assert result is False
