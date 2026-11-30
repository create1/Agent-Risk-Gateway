"""Unit tests for KillSwitchService."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest_asyncio
import redis.asyncio as redis

from gateway.services.killswitch import KillSwitchService


class TestKillSwitchService:
    """Tests for KillSwitchService."""

    @pytest_asyncio.fixture
    def mock_session(self):
        """Create a mock database session."""
        session = AsyncMock()
        session.execute = AsyncMock()
        session.flush = AsyncMock()
        session.add = MagicMock()
        return session

    @pytest_asyncio.fixture
    def mock_redis(self):
        """Create a mock Redis client."""
        redis_client = AsyncMock()
        redis_client.hgetall = AsyncMock()
        redis_client.hset = AsyncMock()
        return redis_client

    @pytest_asyncio.fixture
    def service_no_redis(self, mock_session):
        """Create service without Redis."""
        return KillSwitchService(mock_session, redis_client=None)

    @pytest_asyncio.fixture
    def service_with_redis(self, mock_session, mock_redis):
        """Create service with Redis."""
        return KillSwitchService(mock_session, redis_client=mock_redis)

    # Tests for is_engaged

    async def test_is_engaged_global_engaged_no_redis(self, service_no_redis, mock_session):
        """Test is_engaged returns True when global kill switch is engaged (no Redis)."""
        mock_row = MagicMock()
        mock_row.engaged = True
        mock_row.reason = "Emergency shutdown"

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_row
        mock_session.execute.return_value = mock_result

        engaged, reason = await service_no_redis.is_engaged()

        assert engaged is True
        assert reason == "Emergency shutdown"

    async def test_is_engaged_global_not_engaged(self, service_no_redis, mock_session):
        """Test is_engaged returns False when global kill switch is not engaged."""
        mock_row = MagicMock()
        mock_row.engaged = False
        mock_row.reason = None

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_row
        mock_session.execute.return_value = mock_result

        engaged, reason = await service_no_redis.is_engaged()

        assert engaged is False
        assert reason is None

    async def test_is_engaged_no_record(self, service_no_redis, mock_session):
        """Test is_engaged returns False when no kill switch record exists."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        engaged, reason = await service_no_redis.is_engaged()

        assert engaged is False
        assert reason is None

    async def test_is_engaged_agent_specific(self, service_no_redis, mock_session):
        """Test is_engaged checks agent-specific kill switch when agent_id provided."""
        agent_id = uuid4()

        global_row = MagicMock()
        global_row.engaged = False
        global_result = MagicMock()
        global_result.scalar_one_or_none.return_value = global_row

        agent_row = MagicMock()
        agent_row.engaged = True
        agent_row.reason = "Agent misbehaving"
        agent_result = MagicMock()
        agent_result.scalar_one_or_none.return_value = agent_row

        mock_session.execute.side_effect = [global_result, agent_result]

        engaged, reason = await service_no_redis.is_engaged(agent_id)

        assert engaged is True
        assert reason == "Agent misbehaving"

    async def test_is_engaged_global_takes_precedence(self, service_no_redis, mock_session):
        """Test global kill switch takes precedence over agent-specific."""
        agent_id = uuid4()

        global_row = MagicMock()
        global_row.engaged = True
        global_row.reason = "Global emergency"
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = global_row
        mock_session.execute.return_value = mock_result

        engaged, reason = await service_no_redis.is_engaged(agent_id)

        assert engaged is True
        assert reason == "Global emergency"
        # Agent check should not happen
        assert mock_session.execute.call_count == 1

    # Tests for Redis integration

    async def test_check_global_uses_redis(self, service_with_redis, mock_redis):
        """Test _check_global uses Redis when available."""
        mock_redis.hgetall.return_value = {b"engaged": b"1", b"reason": b"Redis engaged"}

        engaged, reason = await service_with_redis._check_global()

        assert engaged is True
        assert reason == "Redis engaged"
        mock_redis.hgetall.assert_called_once_with("killswitch:global")

    async def test_check_global_redis_not_engaged(self, service_with_redis, mock_redis):
        """Test _check_global returns False when Redis says not engaged."""
        mock_redis.hgetall.return_value = {b"engaged": b"0", b"reason": b""}

        engaged, reason = await service_with_redis._check_global()

        assert engaged is False
        assert reason is None

    async def test_check_global_redis_empty_fallback(
        self, service_with_redis, mock_session, mock_redis
    ):
        """Test _check_global falls back to Postgres when Redis returns empty."""
        mock_redis.hgetall.return_value = {}

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        engaged, reason = await service_with_redis._check_global()

        assert engaged is False
        assert reason is None

    async def test_check_global_redis_error_fallback(
        self, service_with_redis, mock_session, mock_redis
    ):
        """Test _check_global falls back to Postgres on Redis error."""
        mock_redis.hgetall.side_effect = redis.RedisError("Connection failed")

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        engaged, reason = await service_with_redis._check_global()

        assert engaged is False

    async def test_check_agent_uses_redis(self, service_with_redis, mock_redis):
        """Test _check_agent uses Redis when available."""
        agent_id = uuid4()
        mock_redis.hgetall.return_value = {b"engaged": b"1", b"reason": b"Agent stopped"}

        engaged, reason = await service_with_redis._check_agent(agent_id)

        assert engaged is True
        assert reason == "Agent stopped"
        mock_redis.hgetall.assert_called_once_with(f"killswitch:agent:{agent_id}")

    async def test_check_agent_redis_error_fallback(
        self, service_with_redis, mock_session, mock_redis
    ):
        """Test _check_agent falls back to Postgres on Redis error."""
        agent_id = uuid4()
        mock_redis.hgetall.side_effect = redis.RedisError("Connection failed")

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        engaged, reason = await service_with_redis._check_agent(agent_id)

        assert engaged is False

    # Tests for engage

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_engage_global(self, mock_audit, service_no_redis, mock_session):
        """Test engaging global kill switch."""
        mock_session.execute.return_value = MagicMock()

        result = await service_no_redis.engage(
            agent_id=None,
            reason="Emergency shutdown",
            engaged_by="admin",
        )

        assert result is True
        mock_session.execute.assert_called()
        mock_session.flush.assert_called()
        mock_audit.assert_called_once()

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_engage_agent_new_record(self, mock_audit, service_no_redis, mock_session):
        """Test engaging agent-specific kill switch with no existing record."""
        agent_id = uuid4()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        result = await service_no_redis.engage(
            agent_id=agent_id,
            reason="Agent misbehaving",
            engaged_by="admin",
        )

        assert result is True
        mock_session.add.assert_called_once()
        mock_session.flush.assert_called()

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_engage_agent_existing_record(self, mock_audit, service_no_redis, mock_session):
        """Test engaging agent-specific kill switch with existing record."""
        agent_id = uuid4()

        existing_row = MagicMock()
        existing_row.id = uuid4()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_row
        mock_session.execute.return_value = mock_result

        result = await service_no_redis.engage(
            agent_id=agent_id,
            reason="Agent misbehaving",
            engaged_by="admin",
        )

        assert result is True
        # Should update rather than insert
        assert mock_session.execute.call_count >= 2

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_engage_updates_redis(
        self, mock_audit, service_with_redis, mock_session, mock_redis
    ):
        """Test engage updates Redis cache."""
        mock_session.execute.return_value = MagicMock()

        await service_with_redis.engage(
            agent_id=None,
            reason="Emergency",
            engaged_by="admin",
        )

        mock_redis.hset.assert_called_once_with(
            "killswitch:global",
            mapping={"engaged": "1", "reason": "Emergency"},
        )

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_engage_redis_error_continues(
        self, mock_audit, service_with_redis, mock_session, mock_redis
    ):
        """Test engage continues even if Redis fails."""
        mock_session.execute.return_value = MagicMock()
        mock_redis.hset.side_effect = redis.RedisError("Connection failed")

        result = await service_with_redis.engage(
            agent_id=None,
            reason="Emergency",
            engaged_by="admin",
        )

        assert result is True

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_engage_system_actor(self, mock_audit, service_no_redis, mock_session):
        """Test engage with system actor type."""
        mock_session.execute.return_value = MagicMock()

        await service_no_redis.engage(
            agent_id=None,
            reason="Automatic trigger",
            engaged_by="system",
        )

        # Check audit was called with SYSTEM actor type
        audit_call = mock_audit.call_args
        from gateway.db.models import ActorType

        assert audit_call[0][1] == ActorType.SYSTEM

    # Tests for release

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_release_global(self, mock_audit, service_no_redis, mock_session):
        """Test releasing global kill switch."""
        mock_session.execute.return_value = MagicMock()

        result = await service_no_redis.release(
            agent_id=None,
            reason="All clear",
            released_by="admin",
        )

        assert result is True
        mock_session.execute.assert_called()
        mock_session.flush.assert_called()
        mock_audit.assert_called_once()

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_release_agent(self, mock_audit, service_no_redis, mock_session):
        """Test releasing agent-specific kill switch."""
        agent_id = uuid4()
        mock_session.execute.return_value = MagicMock()

        result = await service_no_redis.release(
            agent_id=agent_id,
            reason="Agent fixed",
            released_by="admin",
        )

        assert result is True

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_release_updates_redis(
        self, mock_audit, service_with_redis, mock_session, mock_redis
    ):
        """Test release updates Redis cache."""
        mock_session.execute.return_value = MagicMock()

        await service_with_redis.release(
            agent_id=None,
            reason="All clear",
            released_by="admin",
        )

        mock_redis.hset.assert_called_once_with(
            "killswitch:global",
            mapping={"engaged": "0", "reason": ""},
        )

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_release_agent_redis(
        self, mock_audit, service_with_redis, mock_session, mock_redis
    ):
        """Test release updates agent-specific Redis key."""
        agent_id = uuid4()
        mock_session.execute.return_value = MagicMock()

        await service_with_redis.release(
            agent_id=agent_id,
            reason="Agent fixed",
            released_by="admin",
        )

        mock_redis.hset.assert_called_once_with(
            f"killswitch:agent:{agent_id}",
            mapping={"engaged": "0", "reason": ""},
        )

    @patch("gateway.services.killswitch.write_audit_entry", new_callable=AsyncMock)
    async def test_release_redis_error_continues(
        self, mock_audit, service_with_redis, mock_session, mock_redis
    ):
        """Test release continues even if Redis fails."""
        mock_session.execute.return_value = MagicMock()
        mock_redis.hset.side_effect = redis.RedisError("Connection failed")

        result = await service_with_redis.release(
            agent_id=None,
            reason="All clear",
            released_by="admin",
        )

        assert result is True

    # Tests for check_postgres_authoritative

    async def test_check_postgres_authoritative_global_engaged(
        self, service_no_redis, mock_session
    ):
        """Test check_postgres_authoritative returns True when global engaged."""
        mock_row = MagicMock()
        mock_row.engaged = True
        mock_row.reason = "DB engaged"
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_row
        mock_session.execute.return_value = mock_result

        engaged, reason = await service_no_redis.check_postgres_authoritative()

        assert engaged is True
        assert reason == "DB engaged"

    async def test_check_postgres_authoritative_agent_engaged(self, service_no_redis, mock_session):
        """Test check_postgres_authoritative checks agent when global not engaged."""
        agent_id = uuid4()

        global_result = MagicMock()
        global_result.scalar_one_or_none.return_value = None

        agent_row = MagicMock()
        agent_row.engaged = True
        agent_row.reason = "Agent DB engaged"
        agent_result = MagicMock()
        agent_result.scalar_one_or_none.return_value = agent_row

        mock_session.execute.side_effect = [global_result, agent_result]

        engaged, reason = await service_no_redis.check_postgres_authoritative(agent_id)

        assert engaged is True
        assert reason == "Agent DB engaged"

    async def test_check_postgres_authoritative_not_engaged(self, service_no_redis, mock_session):
        """Test check_postgres_authoritative returns False when not engaged."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        engaged, reason = await service_no_redis.check_postgres_authoritative()

        assert engaged is False
        assert reason is None

    async def test_check_postgres_authoritative_skips_redis(
        self, service_with_redis, mock_session, mock_redis
    ):
        """Test check_postgres_authoritative does NOT use Redis."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        await service_with_redis.check_postgres_authoritative()

        # Redis should not be called
        mock_redis.hgetall.assert_not_called()
