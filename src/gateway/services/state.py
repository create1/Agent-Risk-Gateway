"""Agent state tracking (daily notional, PnL, rate counters)."""

import time
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID

import redis.asyncio as redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.db.models import AgentMode, Order, OrderStatus, Position
from gateway.logging import get_logger
from gateway.settings import get_settings

logger = get_logger(__name__)


class StateService:
    """
    Service for tracking and querying agent state.

    Uses Redis for fast rate limiting with Postgres as fallback.
    """

    def __init__(self, session: AsyncSession, redis_client: redis.Redis | None = None) -> None:
        """
        Initialize state service.

        Args:
            session: Database session
            redis_client: Redis client for rate counters (optional)
        """
        self._session = session
        self._redis = redis_client

    async def get_agent_state(
        self,
        agent_id: UUID,
        mode: AgentMode,
        symbol: str,
    ) -> dict[str, Decimal | int]:
        """
        Get current state for an agent.

        Returns all values needed for policy evaluation.

        Args:
            agent_id: Agent UUID
            mode: Trading mode
            symbol: Symbol for position lookup

        Returns:
            Dict with:
                - daily_notional_usd: Total notional today
                - daily_realized_pnl_usd: Realized PnL today
                - open_orders: Count of open orders
                - orders_last_minute: Orders placed in last 60s
                - position_notional_usd: Current position notional in symbol
                - allocation_used_usd: Total allocation used
                - position_qty: Current position quantity in symbol
        """
        today = date.today()
        agent_id_str = str(agent_id)

        daily_notional = await self._get_daily_notional(agent_id, today)
        daily_pnl = await self._get_daily_realized_pnl(agent_id, mode, today)
        open_orders = await self._get_open_order_count(agent_id)
        orders_last_minute = await self._get_orders_last_minute(agent_id_str)
        position = await self._get_position(agent_id, mode, symbol, today)
        allocation_used = await self._get_allocation_used(agent_id, mode)

        return {
            "daily_notional_usd": daily_notional,
            "daily_realized_pnl_usd": daily_pnl,
            "open_orders": open_orders,
            "orders_last_minute": orders_last_minute,
            "position_notional_usd": position.get("notional_usd", Decimal("0")),
            "allocation_used_usd": allocation_used,
            "position_qty": position.get("qty", Decimal("0")),
        }

    async def _get_daily_notional(self, agent_id: UUID, today: date) -> Decimal:
        """Get total notional traded today."""
        result = await self._session.execute(
            select(func.sum(Order.notional_usd_est))
            .where(Order.agent_id == agent_id)
            .where(Order.status.notin_([OrderStatus.REJECTED.value, OrderStatus.ERROR.value]))
            .where(func.date(Order.created_at) == today)
        )
        total = result.scalar_one_or_none()
        return Decimal(str(total)) if total else Decimal("0")

    async def _get_daily_realized_pnl(
        self,
        agent_id: UUID,
        mode: AgentMode,
        today: date,
    ) -> Decimal:
        """Get realized PnL for today."""
        result = await self._session.execute(
            select(func.sum(Position.realized_pnl_usd_today))
            .where(Position.agent_id == agent_id)
            .where(Position.mode == mode.value)
            .where(Position.day == today)
        )
        total = result.scalar_one_or_none()
        return Decimal(str(total)) if total else Decimal("0")

    async def _get_open_order_count(self, agent_id: UUID) -> int:
        """Get count of open orders."""
        result = await self._session.execute(
            select(func.count())
            .select_from(Order)
            .where(Order.agent_id == agent_id)
            .where(
                Order.status.in_([
                    OrderStatus.SUBMITTED.value,
                    OrderStatus.OPEN.value,
                    OrderStatus.PARTIALLY_FILLED.value,
                ])
            )
        )
        return result.scalar_one() or 0

    async def _get_orders_last_minute(self, agent_id: str) -> int:
        """
        Get count of orders in the last 60 seconds.

        Uses Redis for fast access, falls back to Postgres.
        """
        if self._redis:
            try:
                key = f"rate:{agent_id}:orders"
                now = time.time()
                window_start = now - 60

                await self._redis.zremrangebyscore(key, "-inf", window_start)
                count = await self._redis.zcard(key)
                return int(count)
            except redis.RedisError as e:
                logger.warning("redis_rate_error", error=str(e))

        minute_ago = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        result = await self._session.execute(
            select(func.count())
            .select_from(Order)
            .where(Order.agent_id == UUID(agent_id))
            .where(Order.created_at >= minute_ago)
        )
        return result.scalar_one() or 0

    async def _get_position(
        self,
        agent_id: UUID,
        mode: AgentMode,
        symbol: str,
        today: date,
    ) -> dict[str, Decimal]:
        """Get current position for a symbol."""
        result = await self._session.execute(
            select(Position)
            .where(Position.agent_id == agent_id)
            .where(Position.mode == mode.value)
            .where(Position.symbol == symbol)
            .where(Position.day == today)
        )
        position = result.scalar_one_or_none()

        if position:
            notional = position.qty * position.avg_cost
            return {
                "qty": position.qty,
                "notional_usd": notional,
                "avg_cost": position.avg_cost,
            }
        return {"qty": Decimal("0"), "notional_usd": Decimal("0"), "avg_cost": Decimal("0")}

    async def _get_allocation_used(self, agent_id: UUID, mode: AgentMode) -> Decimal:
        """Get total allocation currently used (sum of position notionals)."""
        today = date.today()
        result = await self._session.execute(
            select(func.sum(Position.qty * Position.avg_cost))
            .where(Position.agent_id == agent_id)
            .where(Position.mode == mode.value)
            .where(Position.day == today)
            .where(Position.qty > 0)
        )
        total = result.scalar_one_or_none()
        return Decimal(str(total)) if total else Decimal("0")

    async def record_order_submitted(self, agent_id: str) -> None:
        """
        Record an order submission for rate limiting.

        Updates Redis rate counter.
        """
        if self._redis:
            try:
                key = f"rate:{agent_id}:orders"
                now = time.time()
                await self._redis.zadd(key, {str(now): now})
                await self._redis.expire(key, 120)
            except redis.RedisError as e:
                logger.warning("redis_rate_record_error", error=str(e))
