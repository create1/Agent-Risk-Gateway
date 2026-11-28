"""Kill switch service."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

import redis.asyncio as redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.audit.writer import write_audit_entry
from gateway.db.models import ActorType, Agent, KillSwitch, KillSwitchScope, Order, OrderStatus
from gateway.logging import get_logger

logger = get_logger(__name__)


@dataclass
class KillResult:
    """Result of engaging kill switch."""

    engaged: bool
    orders_canceled: int
    orders_failed: int
    tokens_revoked: int


class KillSwitchService:
    """
    Service for managing the kill switch.

    Uses Redis for fast reads with Postgres as source of truth.
    """

    GLOBAL_KEY = "killswitch:global"
    AGENT_KEY_PREFIX = "killswitch:agent:"

    def __init__(
        self,
        session: AsyncSession,
        redis_client: redis.Redis | None = None,
    ) -> None:
        """
        Initialize kill switch service.

        Args:
            session: Database session
            redis_client: Redis client for fast path (optional)
        """
        self._session = session
        self._redis = redis_client

    async def is_engaged(self, agent_id: UUID | None = None) -> tuple[bool, str | None]:
        """
        Check if kill switch is engaged.

        Checks global first, then agent-specific if agent_id provided.
        Uses Redis for fast path, falls back to Postgres.

        Args:
            agent_id: Optional agent ID to check agent-specific kill switch

        Returns:
            Tuple of (engaged: bool, reason: str | None)
        """
        global_engaged, global_reason = await self._check_global()
        if global_engaged:
            return True, global_reason

        if agent_id:
            agent_engaged, agent_reason = await self._check_agent(agent_id)
            if agent_engaged:
                return True, agent_reason

        return False, None

    async def _check_global(self) -> tuple[bool, str | None]:
        """Check global kill switch."""
        if self._redis:
            try:
                data = await self._redis.hgetall(self.GLOBAL_KEY)
                if data:
                    engaged = data.get(b"engaged", b"0").decode() == "1"
                    reason = data.get(b"reason", b"").decode() or None
                    return engaged, reason
            except redis.RedisError as e:
                logger.warning("redis_killswitch_error", error=str(e))

        return await self._check_global_postgres()

    async def _check_global_postgres(self) -> tuple[bool, str | None]:
        """Check global kill switch in Postgres."""
        result = await self._session.execute(
            select(KillSwitch).where(
                KillSwitch.scope == KillSwitchScope.GLOBAL.value,
                KillSwitch.agent_id.is_(None),
            )
        )
        row = result.scalar_one_or_none()
        if row and row.engaged:
            return True, row.reason
        return False, None

    async def _check_agent(self, agent_id: UUID) -> tuple[bool, str | None]:
        """Check agent-specific kill switch."""
        if self._redis:
            try:
                key = f"{self.AGENT_KEY_PREFIX}{agent_id}"
                data = await self._redis.hgetall(key)
                if data:
                    engaged = data.get(b"engaged", b"0").decode() == "1"
                    reason = data.get(b"reason", b"").decode() or None
                    return engaged, reason
            except redis.RedisError as e:
                logger.warning("redis_killswitch_agent_error", error=str(e))

        return await self._check_agent_postgres(agent_id)

    async def _check_agent_postgres(self, agent_id: UUID) -> tuple[bool, str | None]:
        """Check agent kill switch in Postgres."""
        result = await self._session.execute(
            select(KillSwitch).where(
                KillSwitch.scope == KillSwitchScope.AGENT.value,
                KillSwitch.agent_id == agent_id,
            )
        )
        row = result.scalar_one_or_none()
        if row and row.engaged:
            return True, row.reason
        return False, None

    async def engage(
        self,
        agent_id: UUID | None,
        reason: str,
        engaged_by: str,
    ) -> bool:
        """
        Engage the kill switch.

        Args:
            agent_id: Agent ID for agent-specific, None for global
            reason: Reason for engaging
            engaged_by: Who engaged it (admin username or 'system')

        Returns:
            True if engaged successfully
        """
        now = datetime.now(UTC)
        scope = KillSwitchScope.AGENT if agent_id else KillSwitchScope.GLOBAL

        if agent_id:
            existing = await self._session.execute(
                select(KillSwitch).where(
                    KillSwitch.scope == scope.value,
                    KillSwitch.agent_id == agent_id,
                )
            )
            row = existing.scalar_one_or_none()

            if row:
                await self._session.execute(
                    update(KillSwitch)
                    .where(KillSwitch.id == row.id)
                    .values(
                        engaged=True,
                        engaged_at=now,
                        engaged_by=engaged_by,
                        reason=reason,
                    )
                )
            else:
                new_row = KillSwitch(
                    scope=scope,
                    agent_id=agent_id,
                    engaged=True,
                    engaged_at=now,
                    engaged_by=engaged_by,
                    reason=reason,
                )
                self._session.add(new_row)
        else:
            await self._session.execute(
                update(KillSwitch)
                .where(
                    KillSwitch.scope == scope.value,
                    KillSwitch.agent_id.is_(None),
                )
                .values(
                    engaged=True,
                    engaged_at=now,
                    engaged_by=engaged_by,
                    reason=reason,
                )
            )

        await self._session.flush()

        if self._redis:
            try:
                if agent_id:
                    key = f"{self.AGENT_KEY_PREFIX}{agent_id}"
                else:
                    key = self.GLOBAL_KEY
                await self._redis.hset(key, mapping={"engaged": "1", "reason": reason})
            except redis.RedisError as e:
                logger.warning("redis_killswitch_set_error", error=str(e))

        await write_audit_entry(
            self._session,
            ActorType.ADMIN if engaged_by != "system" else ActorType.SYSTEM,
            engaged_by,
            "kill_engaged",
            {
                "scope": scope.value,
                "agent_id": str(agent_id) if agent_id else None,
                "reason": reason,
            },
        )

        return True

    async def engage_with_cancellation(
        self,
        agent_id: UUID | None,
        reason: str,
        engaged_by: str,
        cancel_orders: bool = True,
        cancel_account_wide: bool = False,
        revoke_tokens: bool = False,
    ) -> KillResult:
        """
        Engage kill switch and optionally cancel orders and revoke tokens.

        Args:
            agent_id: Agent ID for agent-specific, None for global
            reason: Reason for engaging
            engaged_by: Who engaged it
            cancel_orders: Cancel tracked open orders
            cancel_account_wide: Use exchange cancel-all (cancels ALL orders on account)
            revoke_tokens: Revoke agent tokens in scope

        Returns:
            KillResult with counts
        """
        await self.engage(agent_id, reason, engaged_by)

        orders_canceled = 0
        orders_failed = 0
        tokens_revoked = 0

        if cancel_orders:
            canceled, failed = await self._cancel_open_orders(
                agent_id,
                cancel_account_wide,
            )
            orders_canceled = canceled
            orders_failed = failed

        if revoke_tokens:
            tokens_revoked = await self._revoke_tokens(agent_id)

        await write_audit_entry(
            self._session,
            ActorType.ADMIN if engaged_by != "system" else ActorType.SYSTEM,
            engaged_by,
            "kill_engaged",
            {
                "scope": "agent" if agent_id else "global",
                "agent_id": str(agent_id) if agent_id else None,
                "reason": reason,
                "orders_canceled": orders_canceled,
                "orders_failed": orders_failed,
                "tokens_revoked": tokens_revoked,
                "cancel_account_wide": cancel_account_wide,
            },
        )

        return KillResult(
            engaged=True,
            orders_canceled=orders_canceled,
            orders_failed=orders_failed,
            tokens_revoked=tokens_revoked,
        )

    async def _cancel_open_orders(
        self,
        agent_id: UUID | None,
        cancel_account_wide: bool,
    ) -> tuple[int, int]:
        """
        Cancel open orders for scope.

        Returns:
            Tuple of (canceled_count, failed_count)
        """
        query = select(Order).where(
            Order.status.in_([
                OrderStatus.SUBMITTED.value,
                OrderStatus.OPEN.value,
                OrderStatus.PARTIALLY_FILLED.value,
            ])
        )

        if agent_id:
            query = query.where(Order.agent_id == agent_id)

        result = await self._session.execute(query)
        orders = list(result.scalars().all())

        if not orders:
            return 0, 0

        canceled = 0
        failed = 0

        for order in orders:
            try:
                if order.exchange_order_id:
                    success = await self._cancel_order_on_exchange(order)
                    if success:
                        canceled += 1
                    else:
                        failed += 1
                else:
                    await self._session.execute(
                        update(Order)
                        .where(Order.id == order.id)
                        .values(status=OrderStatus.CANCELED)
                    )
                    canceled += 1

            except Exception as e:
                logger.warning(
                    "kill_cancel_order_failed",
                    order_id=str(order.id),
                    error=str(e),
                )
                failed += 1

        return canceled, failed

    async def _cancel_order_on_exchange(self, order: Order) -> bool:
        """
        Cancel order on exchange.

        Returns:
            True if cancelled successfully
        """
        from gateway.exchanges.registry import get_registry

        try:
            registry = get_registry()

            result = await self._session.execute(
                select(Agent).where(Agent.id == order.agent_id)
            )
            agent = result.scalar_one_or_none()
            if agent is None:
                return False

            adapter = await registry.get_adapter(self._session, agent)
            success = await adapter.cancel_order(order.exchange_order_id, order.symbol)

            if success:
                await self._session.execute(
                    update(Order)
                    .where(Order.id == order.id)
                    .values(status=OrderStatus.CANCELED)
                )

            return success

        except Exception as e:
            logger.warning(
                "exchange_cancel_failed",
                order_id=str(order.id),
                error=str(e),
            )
            return False

    async def _revoke_tokens(self, agent_id: UUID | None) -> int:
        """
        Revoke tokens in scope.

        Returns:
            Number of tokens revoked
        """
        from gateway.db.models import AgentToken

        now = datetime.now(UTC)
        query = update(AgentToken).where(AgentToken.revoked_at.is_(None))

        if agent_id:
            query = query.where(AgentToken.agent_id == agent_id)

        query = query.values(revoked_at=now)
        result = await self._session.execute(query)

        return result.rowcount

    async def release(
        self,
        agent_id: UUID | None,
        reason: str,
        released_by: str,
    ) -> bool:
        """
        Release the kill switch.

        Args:
            agent_id: Agent ID for agent-specific, None for global
            reason: Reason for releasing
            released_by: Who released it (admin username)

        Returns:
            True if released successfully
        """
        scope = KillSwitchScope.AGENT if agent_id else KillSwitchScope.GLOBAL

        if agent_id:
            await self._session.execute(
                update(KillSwitch)
                .where(
                    KillSwitch.scope == scope.value,
                    KillSwitch.agent_id == agent_id,
                )
                .values(engaged=False)
            )
        else:
            await self._session.execute(
                update(KillSwitch)
                .where(
                    KillSwitch.scope == scope.value,
                    KillSwitch.agent_id.is_(None),
                )
                .values(engaged=False)
            )

        await self._session.flush()

        if self._redis:
            try:
                if agent_id:
                    key = f"{self.AGENT_KEY_PREFIX}{agent_id}"
                else:
                    key = self.GLOBAL_KEY
                await self._redis.hset(key, mapping={"engaged": "0", "reason": ""})
            except redis.RedisError as e:
                logger.warning("redis_killswitch_release_error", error=str(e))

        await write_audit_entry(
            self._session,
            ActorType.ADMIN,
            released_by,
            "kill_released",
            {
                "scope": scope.value,
                "agent_id": str(agent_id) if agent_id else None,
                "reason": reason,
            },
        )

        return True

    async def check_postgres_authoritative(self, agent_id: UUID | None = None) -> tuple[bool, str | None]:
        """
        Check kill switch state directly from Postgres (authoritative).

        Use this for the final check before sending orders (step 10).

        Args:
            agent_id: Optional agent ID

        Returns:
            Tuple of (engaged: bool, reason: str | None)
        """
        global_engaged, global_reason = await self._check_global_postgres()
        if global_engaged:
            return True, global_reason

        if agent_id:
            agent_engaged, agent_reason = await self._check_agent_postgres(agent_id)
            if agent_engaged:
                return True, agent_reason

        return False, None
