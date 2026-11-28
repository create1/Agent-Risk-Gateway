"""Tests for kill switch service."""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from gateway.db.models import (
    Agent,
    AgentMode,
    AgentStatus,
    AgentToken,
    Decision,
    DecisionResult,
    ExchangeAccount,
    KillSwitch,
    KillSwitchScope,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)
from gateway.services.killswitch import KillResult, KillSwitchService


class TestKillSwitchServiceUnit:
    """Unit tests for KillSwitchService with mocks."""

    def test_kill_result_dataclass(self):
        """Test KillResult dataclass."""
        result = KillResult(
            engaged=True,
            orders_canceled=5,
            orders_failed=1,
            tokens_revoked=2,
        )
        assert result.engaged is True
        assert result.orders_canceled == 5
        assert result.orders_failed == 1
        assert result.tokens_revoked == 2

    @pytest.mark.asyncio
    async def test_engage_calls_database(self):
        """Test that engage writes to database."""
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result
        mock_session.flush = AsyncMock()
        mock_session.add = MagicMock()

        service = KillSwitchService(mock_session, None)

        await service.engage(None, "Test", "admin")

        assert mock_session.execute.called

    @pytest.mark.asyncio
    async def test_is_engaged_checks_global_first(self):
        """Test that is_engaged checks global kill switch first."""
        mock_session = AsyncMock()
        mock_result = MagicMock()

        mock_ks = MagicMock()
        mock_ks.engaged = True
        mock_ks.reason = "Global kill"
        mock_result.scalar_one_or_none.return_value = mock_ks
        mock_session.execute.return_value = mock_result

        service = KillSwitchService(mock_session, None)
        engaged, reason = await service.is_engaged(uuid4())

        assert engaged is True
        assert reason == "Global kill"

    @pytest.mark.asyncio
    async def test_redis_fallback_to_postgres(self):
        """Test that Redis errors fall back to Postgres."""
        import redis

        mock_session = AsyncMock()
        mock_redis = MagicMock()

        mock_redis.hgetall = AsyncMock(side_effect=redis.RedisError("Connection failed"))

        mock_result = MagicMock()
        mock_ks = MagicMock()
        mock_ks.engaged = False
        mock_result.scalar_one_or_none.return_value = mock_ks
        mock_session.execute.return_value = mock_result

        service = KillSwitchService(mock_session, mock_redis)
        engaged, reason = await service._check_global()

        assert mock_session.execute.called

    @pytest.mark.asyncio
    async def test_postgres_authoritative_bypasses_redis(self):
        """Test that check_postgres_authoritative only uses Postgres."""
        mock_session = AsyncMock()
        mock_redis = MagicMock()

        mock_result = MagicMock()
        mock_ks = MagicMock()
        mock_ks.engaged = True
        mock_ks.reason = "Authoritative"
        mock_result.scalar_one_or_none.return_value = mock_ks
        mock_session.execute.return_value = mock_result

        service = KillSwitchService(mock_session, mock_redis)
        engaged, reason = await service.check_postgres_authoritative(None)

        assert engaged is True
        assert reason == "Authoritative"
        assert not mock_redis.hgetall.called


class TestKillSwitchTiming:
    """Tests for kill switch timing requirements."""

    @pytest.mark.asyncio
    async def test_engage_completes_quickly(self):
        """Test that engage operation completes quickly."""
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result
        mock_session.flush = AsyncMock()
        mock_session.add = MagicMock()

        service = KillSwitchService(mock_session, None)

        start = datetime.now(UTC)
        await service.engage(None, "Emergency", "admin")
        end = datetime.now(UTC)

        elapsed = (end - start).total_seconds()
        assert elapsed < 1.0, f"Kill switch took {elapsed}s, expected < 1s"


class TestKillSwitchWithCancellation:
    """Tests for kill switch with order cancellation."""

    @pytest.mark.asyncio
    async def test_engage_with_cancellation_returns_result(self):
        """Test engage_with_cancellation returns proper result."""
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_result.scalars.return_value.all.return_value = []
        mock_session.execute.return_value = mock_result
        mock_session.flush = AsyncMock()
        mock_session.add = MagicMock()

        service = KillSwitchService(mock_session, None)

        result = await service.engage_with_cancellation(
            None,
            "Test",
            "admin",
            cancel_orders=False,
            revoke_tokens=False,
        )

        assert isinstance(result, KillResult)
        assert result.engaged is True

    @pytest.mark.asyncio
    async def test_cancel_orders_queries_open_orders(self):
        """Test that _cancel_open_orders queries for open orders."""
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_session.execute.return_value = mock_result

        service = KillSwitchService(mock_session, None)
        canceled, failed = await service._cancel_open_orders(uuid4(), False)

        assert canceled == 0
        assert failed == 0
        assert mock_session.execute.called

    @pytest.mark.asyncio
    async def test_revoke_tokens_updates_database(self):
        """Test that _revoke_tokens updates token records."""
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.rowcount = 3
        mock_session.execute.return_value = mock_result

        service = KillSwitchService(mock_session, None)
        revoked = await service._revoke_tokens(uuid4())

        assert revoked == 3
