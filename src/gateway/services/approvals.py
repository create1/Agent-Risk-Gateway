"""Approvals service for order approval workflow."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.audit.writer import write_audit_entry
from gateway.db.models import (
    ActorType,
    Agent,
    AgentPolicy,
    Approval,
    ApprovalStatus,
    Order,
    OrderStatus,
)
from gateway.logging import get_logger
from gateway.services.policy_loader import load_policy_from_dict
from gateway.settings import get_settings

logger = get_logger(__name__)


class ApprovalError(Exception):
    """Approval error."""

    pass


class ApprovalService:
    """Service for managing order approvals."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize approval service."""
        self._session = session
        self._settings = get_settings()

    async def get_pending_approvals(
        self,
        agent_id: UUID | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """
        Get pending approvals.

        Args:
            agent_id: Optional filter by agent
            limit: Max number to return

        Returns:
            List of approval details
        """
        query = (
            select(Approval, Order, Agent)
            .join(Order, Order.approval_id == Approval.id)
            .join(Agent, Agent.id == Order.agent_id)
            .where(Approval.status == ApprovalStatus.PENDING.value)
        )

        if agent_id:
            query = query.where(Order.agent_id == agent_id)

        query = query.order_by(Approval.requested_at.asc()).limit(limit)
        result = await self._session.execute(query)

        approvals = []
        for approval, order, agent in result.all():
            approvals.append({
                "approval_id": str(approval.id),
                "order_id": str(order.id),
                "agent_id": str(agent.id),
                "agent_name": agent.name,
                "symbol": order.symbol,
                "side": order.side.value if hasattr(order.side, "value") else order.side,
                "type": order.type.value if hasattr(order.type, "value") else order.type,
                "amount": str(order.amount),
                "price": str(order.price) if order.price else None,
                "notional_usd": str(order.notional_usd_est),
                "reason": order.reason,
                "requested_at": approval.requested_at.isoformat(),
                "expires_at": approval.expires_at.isoformat(),
            })

        return approvals

    async def approve(
        self,
        approval_id: UUID,
        decided_by: str,
        note: str | None = None,
    ) -> dict:
        """
        Approve an order.

        Args:
            approval_id: Approval ID
            decided_by: Admin username
            note: Optional note

        Returns:
            Result with order details

        Raises:
            ApprovalError: If approval fails
        """
        approval = await self._get_approval(approval_id)

        if approval is None:
            raise ApprovalError("Approval not found")

        status = approval.status.value if hasattr(approval.status, "value") else approval.status
        if status != "pending":
            raise ApprovalError(f"Approval is not pending: {status}")

        now = datetime.now(UTC)
        if now > approval.expires_at:
            await self._expire_approval(approval)
            raise ApprovalError("Approval has expired")

        order = await self._get_order(approval.order_id)
        if order is None:
            raise ApprovalError("Order not found")

        await self._session.execute(
            update(Approval)
            .where(Approval.id == approval_id)
            .values(
                status=ApprovalStatus.APPROVED,
                decided_at=now,
                decided_by=decided_by,
                note=note,
            )
        )

        await write_audit_entry(
            self._session,
            ActorType.ADMIN,
            decided_by,
            "approval_decided",
            {
                "approval_id": str(approval_id),
                "order_id": str(order.id),
                "decision": "approved",
                "note": note,
            },
        )

        await self._session.flush()

        return {
            "approval_id": str(approval_id),
            "order_id": str(order.id),
            "decision": "approved",
            "decided_by": decided_by,
            "decided_at": now.isoformat(),
        }

    async def deny(
        self,
        approval_id: UUID,
        decided_by: str,
        note: str | None = None,
    ) -> dict:
        """
        Deny an order.

        Args:
            approval_id: Approval ID
            decided_by: Admin username
            note: Optional note

        Returns:
            Result dict
        """
        approval = await self._get_approval(approval_id)

        if approval is None:
            raise ApprovalError("Approval not found")

        status = approval.status.value if hasattr(approval.status, "value") else approval.status
        if status != "pending":
            raise ApprovalError(f"Approval is not pending: {status}")

        order = await self._get_order(approval.order_id)
        if order is None:
            raise ApprovalError("Order not found")

        now = datetime.now(UTC)

        await self._session.execute(
            update(Approval)
            .where(Approval.id == approval_id)
            .values(
                status=ApprovalStatus.DENIED,
                decided_at=now,
                decided_by=decided_by,
                note=note,
            )
        )

        await self._session.execute(
            update(Order)
            .where(Order.id == order.id)
            .values(status=OrderStatus.REJECTED)
        )

        await write_audit_entry(
            self._session,
            ActorType.ADMIN,
            decided_by,
            "approval_decided",
            {
                "approval_id": str(approval_id),
                "order_id": str(order.id),
                "decision": "denied",
                "note": note,
            },
        )

        await self._session.flush()

        return {
            "approval_id": str(approval_id),
            "order_id": str(order.id),
            "decision": "denied",
            "decided_by": decided_by,
            "decided_at": now.isoformat(),
        }

    async def expire_pending(self) -> int:
        """
        Expire all pending approvals that have passed their expiration time.

        Returns:
            Number of approvals expired
        """
        now = datetime.now(UTC)

        result = await self._session.execute(
            select(Approval)
            .where(Approval.status == ApprovalStatus.PENDING.value)
            .where(Approval.expires_at < now)
        )

        expired_count = 0
        for approval in result.scalars().all():
            await self._expire_approval(approval)
            expired_count += 1

        if expired_count > 0:
            logger.info("approvals_expired", count=expired_count)

        return expired_count

    async def _expire_approval(self, approval: Approval) -> None:
        """Mark approval as expired and update order."""
        now = datetime.now(UTC)

        await self._session.execute(
            update(Approval)
            .where(Approval.id == approval.id)
            .values(
                status=ApprovalStatus.EXPIRED,
                decided_at=now,
            )
        )

        await self._session.execute(
            update(Order)
            .where(Order.id == approval.order_id)
            .values(status=OrderStatus.EXPIRED)
        )

        await write_audit_entry(
            self._session,
            ActorType.SYSTEM,
            "gateway",
            "approval_decided",
            {
                "approval_id": str(approval.id),
                "order_id": str(approval.order_id),
                "decision": "expired",
            },
        )

    async def _get_approval(self, approval_id: UUID) -> Approval | None:
        """Get approval by ID."""
        result = await self._session.execute(
            select(Approval).where(Approval.id == approval_id)
        )
        return result.scalar_one_or_none()

    async def _get_order(self, order_id: UUID) -> Order | None:
        """Get order by ID."""
        result = await self._session.execute(
            select(Order).where(Order.id == order_id)
        )
        return result.scalar_one_or_none()


class ApprovalExpiryWorker:
    """Background worker that expires pending approvals."""

    def __init__(self, interval_seconds: int = 10) -> None:
        """Initialize worker."""
        self._interval = interval_seconds
        self._running = False

    async def start(self) -> None:
        """Start expiry worker loop."""
        from gateway.db.session import get_session

        self._running = True
        logger.info("approval_expiry_worker_started")

        while self._running:
            try:
                async with get_session() as session:
                    service = ApprovalService(session)
                    expired = await service.expire_pending()
                    if expired > 0:
                        await session.commit()
            except Exception:
                logger.exception("approval_expiry_error")

            await asyncio.sleep(self._interval)

    async def stop(self) -> None:
        """Stop worker."""
        self._running = False
        logger.info("approval_expiry_worker_stopped")
