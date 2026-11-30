"""Unit tests for StateService."""

from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest_asyncio
import redis.asyncio as redis

from gateway.db.models import AgentMode
from gateway.services.state import StateService


class TestStateService:
    """Tests for StateService."""

    @pytest_asyncio.fixture
    def mock_session(self):
        """Create a mock database session."""
        session = AsyncMock()
        session.execute = AsyncMock()
        return session

    @pytest_asyncio.fixture
    def mock_redis(self):
        """Create a mock Redis client."""
        redis_client = AsyncMock()
        redis_client.zremrangebyscore = AsyncMock()
        redis_client.zcard = AsyncMock()
        redis_client.zadd = AsyncMock()
        redis_client.expire = AsyncMock()
        return redis_client

    @pytest_asyncio.fixture
    def service_no_redis(self, mock_session):
        """Create service without Redis."""
        return StateService(mock_session, redis_client=None)

    @pytest_asyncio.fixture
    def service_with_redis(self, mock_session, mock_redis):
        """Create service with Redis."""
        return StateService(mock_session, redis_client=mock_redis)

    # Tests for get_agent_state

    async def test_get_agent_state_returns_all_fields(self, service_no_redis, mock_session):
        """Test get_agent_state returns all required fields."""
        agent_id = uuid4()

        # Set up the mock to return different results for different calls
        # Order: daily_notional, daily_pnl, open_orders, orders_last_minute, position, allocation
        results = []

        # daily_notional
        r1 = MagicMock()
        r1.scalar_one_or_none.return_value = Decimal("1000")
        results.append(r1)

        # daily_pnl
        r2 = MagicMock()
        r2.scalar_one_or_none.return_value = Decimal("-50")
        results.append(r2)

        # open_orders
        r3 = MagicMock()
        r3.scalar_one.return_value = 3
        results.append(r3)

        # orders_last_minute (falls through to postgres)
        r4 = MagicMock()
        r4.scalar_one.return_value = 2
        results.append(r4)

        # position
        r5 = MagicMock()
        r5.scalar_one_or_none.return_value = None
        results.append(r5)

        # allocation
        r6 = MagicMock()
        r6.scalar_one_or_none.return_value = Decimal("800")
        results.append(r6)

        mock_session.execute.side_effect = results

        state = await service_no_redis.get_agent_state(
            agent_id=agent_id,
            mode=AgentMode.PAPER,
            symbol="BTC/USD",
        )

        assert "daily_notional_usd" in state
        assert "daily_realized_pnl_usd" in state
        assert "open_orders" in state
        assert "orders_last_minute" in state
        assert "position_notional_usd" in state
        assert "allocation_used_usd" in state
        assert "position_qty" in state

    async def test_get_agent_state_calls_all_helpers(self, service_no_redis, mock_session):
        """Test get_agent_state calls all helper methods."""
        agent_id = uuid4()

        with (
            patch.object(
                service_no_redis, "_get_daily_notional", new_callable=AsyncMock
            ) as mock_notional,
            patch.object(
                service_no_redis, "_get_daily_realized_pnl", new_callable=AsyncMock
            ) as mock_pnl,
            patch.object(
                service_no_redis, "_get_open_order_count", new_callable=AsyncMock
            ) as mock_open,
            patch.object(
                service_no_redis, "_get_orders_last_minute", new_callable=AsyncMock
            ) as mock_rate,
            patch.object(service_no_redis, "_get_position", new_callable=AsyncMock) as mock_pos,
            patch.object(
                service_no_redis, "_get_allocation_used", new_callable=AsyncMock
            ) as mock_alloc,
        ):
            mock_notional.return_value = Decimal("1000")
            mock_pnl.return_value = Decimal("-50")
            mock_open.return_value = 3
            mock_rate.return_value = 2
            mock_pos.return_value = {"qty": Decimal("0.5"), "notional_usd": Decimal("500")}
            mock_alloc.return_value = Decimal("800")

            state = await service_no_redis.get_agent_state(
                agent_id=agent_id,
                mode=AgentMode.PAPER,
                symbol="BTC/USD",
            )

            assert state["daily_notional_usd"] == Decimal("1000")
            assert state["daily_realized_pnl_usd"] == Decimal("-50")
            assert state["open_orders"] == 3
            assert state["orders_last_minute"] == 2
            assert state["position_notional_usd"] == Decimal("500")
            assert state["allocation_used_usd"] == Decimal("800")
            assert state["position_qty"] == Decimal("0.5")

    # Tests for _get_daily_notional

    async def test_get_daily_notional_with_orders(self, service_no_redis, mock_session):
        """Test _get_daily_notional returns sum of notionals."""
        agent_id = uuid4()
        today = date.today()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = Decimal("5000.50")
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_daily_notional(agent_id, today)

        assert result == Decimal("5000.50")

    async def test_get_daily_notional_no_orders(self, service_no_redis, mock_session):
        """Test _get_daily_notional returns 0 when no orders."""
        agent_id = uuid4()
        today = date.today()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_daily_notional(agent_id, today)

        assert result == Decimal("0")

    # Tests for _get_daily_realized_pnl

    async def test_get_daily_realized_pnl_with_positions(self, service_no_redis, mock_session):
        """Test _get_daily_realized_pnl returns sum of PnL."""
        agent_id = uuid4()
        today = date.today()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = Decimal("-150.25")
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_daily_realized_pnl(agent_id, AgentMode.PAPER, today)

        assert result == Decimal("-150.25")

    async def test_get_daily_realized_pnl_no_positions(self, service_no_redis, mock_session):
        """Test _get_daily_realized_pnl returns 0 when no positions."""
        agent_id = uuid4()
        today = date.today()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_daily_realized_pnl(agent_id, AgentMode.PAPER, today)

        assert result == Decimal("0")

    # Tests for _get_open_order_count

    async def test_get_open_order_count_with_orders(self, service_no_redis, mock_session):
        """Test _get_open_order_count returns count of open orders."""
        agent_id = uuid4()

        mock_result = MagicMock()
        mock_result.scalar_one.return_value = 5
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_open_order_count(agent_id)

        assert result == 5

    async def test_get_open_order_count_no_orders(self, service_no_redis, mock_session):
        """Test _get_open_order_count returns 0 when no orders."""
        agent_id = uuid4()

        mock_result = MagicMock()
        mock_result.scalar_one.return_value = None
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_open_order_count(agent_id)

        assert result == 0

    # Tests for _get_orders_last_minute with Redis

    async def test_get_orders_last_minute_redis(self, service_with_redis, mock_redis):
        """Test _get_orders_last_minute uses Redis when available."""
        agent_id = str(uuid4())

        mock_redis.zremrangebyscore.return_value = 0
        mock_redis.zcard.return_value = 3

        result = await service_with_redis._get_orders_last_minute(agent_id)

        assert result == 3
        mock_redis.zremrangebyscore.assert_called_once()
        mock_redis.zcard.assert_called_once()

    async def test_get_orders_last_minute_redis_error_fallback(
        self, service_with_redis, mock_session, mock_redis
    ):
        """Test _get_orders_last_minute falls back to Postgres on Redis error."""
        agent_id = str(uuid4())

        mock_redis.zremrangebyscore.side_effect = redis.RedisError("Connection failed")

        mock_result = MagicMock()
        mock_result.scalar_one.return_value = 2
        mock_session.execute.return_value = mock_result

        result = await service_with_redis._get_orders_last_minute(agent_id)

        assert result == 2

    async def test_get_orders_last_minute_no_redis(self, service_no_redis, mock_session):
        """Test _get_orders_last_minute uses Postgres when no Redis."""
        agent_id = str(uuid4())

        mock_result = MagicMock()
        mock_result.scalar_one.return_value = 4
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_orders_last_minute(agent_id)

        assert result == 4

    async def test_get_orders_last_minute_postgres_no_orders(self, service_no_redis, mock_session):
        """Test _get_orders_last_minute returns 0 when no orders in Postgres."""
        agent_id = str(uuid4())

        mock_result = MagicMock()
        mock_result.scalar_one.return_value = None
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_orders_last_minute(agent_id)

        assert result == 0

    # Tests for _get_position

    async def test_get_position_with_position(self, service_no_redis, mock_session):
        """Test _get_position returns position details."""
        agent_id = uuid4()
        today = date.today()

        mock_position = MagicMock()
        mock_position.qty = Decimal("1.5")
        mock_position.avg_cost = Decimal("50000")

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_position
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_position(agent_id, AgentMode.PAPER, "BTC/USD", today)

        assert result["qty"] == Decimal("1.5")
        assert result["avg_cost"] == Decimal("50000")
        assert result["notional_usd"] == Decimal("75000")

    async def test_get_position_no_position(self, service_no_redis, mock_session):
        """Test _get_position returns zeros when no position."""
        agent_id = uuid4()
        today = date.today()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_position(agent_id, AgentMode.PAPER, "BTC/USD", today)

        assert result["qty"] == Decimal("0")
        assert result["notional_usd"] == Decimal("0")
        assert result["avg_cost"] == Decimal("0")

    # Tests for _get_allocation_used

    async def test_get_allocation_used_with_positions(self, service_no_redis, mock_session):
        """Test _get_allocation_used returns sum of position notionals."""
        agent_id = uuid4()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = Decimal("15000.50")
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_allocation_used(agent_id, AgentMode.PAPER)

        assert result == Decimal("15000.50")

    async def test_get_allocation_used_no_positions(self, service_no_redis, mock_session):
        """Test _get_allocation_used returns 0 when no positions."""
        agent_id = uuid4()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        result = await service_no_redis._get_allocation_used(agent_id, AgentMode.PAPER)

        assert result == Decimal("0")

    # Tests for record_order_submitted

    async def test_record_order_submitted_with_redis(self, service_with_redis, mock_redis):
        """Test record_order_submitted updates Redis rate counter."""
        agent_id = str(uuid4())

        await service_with_redis.record_order_submitted(agent_id)

        mock_redis.zadd.assert_called_once()
        mock_redis.expire.assert_called_once()

    async def test_record_order_submitted_no_redis(self, service_no_redis):
        """Test record_order_submitted does nothing without Redis."""
        agent_id = str(uuid4())

        # Should not raise
        await service_no_redis.record_order_submitted(agent_id)

    async def test_record_order_submitted_redis_error(self, service_with_redis, mock_redis):
        """Test record_order_submitted handles Redis errors gracefully."""
        agent_id = str(uuid4())
        mock_redis.zadd.side_effect = redis.RedisError("Connection failed")

        # Should not raise
        await service_with_redis.record_order_submitted(agent_id)

    async def test_record_order_submitted_sets_expiry(self, service_with_redis, mock_redis):
        """Test record_order_submitted sets TTL on the key."""
        agent_id = str(uuid4())

        await service_with_redis.record_order_submitted(agent_id)

        key = f"rate:{agent_id}:orders"
        mock_redis.expire.assert_called_once_with(key, 120)
