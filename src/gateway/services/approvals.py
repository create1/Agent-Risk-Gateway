"""Approval service for order approvals."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.audit.writer import write_audit_entry
from gateway.db.models import (
    ActorType,
    Agent,
    Approval,
    ApprovalStatus,
    Order,
    OrderStatus,
)
from gateway.exchanges.adapter import ExchangeAdapter
from gateway.logging import get_logger
from gateway.services.killswitch import KillSwitchService
from gateway.services.policy_client import OPAClient
from gateway.services.webhooks import WebhookService

logger = get_logger(__name__)


class ApprovalError(Exception):
    """Base class for approval errors."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class ApprovalNotFoundError(ApprovalError):
    """Approval not found."""

    def __init__(self, approval_id: UUID) -> None:
        super().__init__("NOT_FOUND", f"Approval not found: {approval_id}")


class ApprovalExpiredError(ApprovalError):
    """Approval has expired."""

    def __init__(self, approval_id: UUID) -> None:
        super().__init__("EXPIRED", f"Approval has expired: {approval_id}")


class ApprovalAlreadyDecidedError(ApprovalError):
    """Approval has already been decided."""

    def __init__(self, approval_id: UUID, status: str) -> None:
        super().__init__("ALREADY_DECIDED", f"Approval already {status}: {approval_id}")


class ApprovalService:
    """Service for managing order approvals."""

    def __init__(
        self,
        session: AsyncSession,
        opa_client: OPAClient | None = None,
        adapter: ExchangeAdapter | None = None,
    ) -> None:
        self._session = session
        self._opa = opa_client
        self._adapter = adapter
        self._killswitch = KillSwitchService(session, None)

    async def get_pending_approvals(self) -> list[dict]:
        """Get all pending approvals with order details."""
        result = await self._session.execute(
            select(Approval, Order, Agent)
            .join(Order, Approval.order_id == Order.id)
            .join(Agent, Order.agent_id == Agent.id)
            .where(Approval.status == ApprovalStatus.PENDING)
            .order_by(Approval.requested_at.desc())
        )
        rows = result.all()

        approvals = []
        for approval, order, agent in rows:
            approvals.append(
                {
                    "approval_id": str(approval.id),
                    "order_id": str(order.id),
                    "agent_name": agent.name,
                    "agent_id": str(agent.id),
                    "symbol": order.symbol,
                    "side": order.side.value if hasattr(order.side, "value") else order.side,
                    "type": order.type.value if hasattr(order.type, "value") else order.type,
                    "amount": str(order.amount),
                    "price": str(order.price) if order.price else None,
                    "notional_usd": str(order.notional_usd_est),
                    "reason": order.reason,
                    "requested_at": approval.requested_at.isoformat(),
                    "expires_at": approval.expires_at.isoformat(),
                }
            )

        return approvals

    async def get_approval(self, approval_id: UUID) -> dict | None:
        """Get approval details by ID."""
        result = await self._session.execute(
            select(Approval, Order, Agent)
            .join(Order, Approval.order_id == Order.id)
            .join(Agent, Order.agent_id == Agent.id)
            .where(Approval.id == approval_id)
        )
        row = result.one_or_none()

        if row is None:
            return None

        approval, order, agent = row

        return {
            "approval_id": str(approval.id),
            "order_id": str(order.id),
            "agent_name": agent.name,
            "agent_id": str(agent.id),
            "symbol": order.symbol,
            "side": order.side.value if hasattr(order.side, "value") else order.side,
            "type": order.type.value if hasattr(order.type, "value") else order.type,
            "amount": str(order.amount),
            "price": str(order.price) if order.price else None,
            "notional_usd": str(order.notional_usd_est),
            "reason": order.reason,
            "status": approval.status.value
            if hasattr(approval.status, "value")
            else approval.status,
            "requested_at": approval.requested_at.isoformat(),
            "expires_at": approval.expires_at.isoformat(),
            "decided_at": approval.decided_at.isoformat() if approval.decided_at else None,
            "decided_by": approval.decided_by,
            "note": approval.note,
        }

    async def approve(
        self,
        approval_id: UUID,
        decided_by: str,
        note: str | None = None,
    ) -> dict:
        """
        Approve an order.

        Returns the updated approval details.
        """
        approval = await self._get_approval_or_raise(approval_id)
        await self._check_not_decided(approval)
        await self._check_not_expired(approval)

        result = await self._session.execute(
            select(Order, Agent)
            .join(Agent, Order.agent_id == Agent.id)
            .where(Order.id == approval.order_id)
        )
        row = result.one_or_none()
        if row is None:
            raise ApprovalError("ORDER_NOT_FOUND", "Associated order not found")

        order, agent = row

        engaged, reason = await self._killswitch.check_postgres_authoritative(agent.id)
        if engaged:
            await self._session.execute(
                update(Approval)
                .where(Approval.id == approval_id)
                .values(
                    status=ApprovalStatus.DENIED,
                    decided_at=datetime.now(UTC),
                    decided_by="system",
                    note=f"Kill switch engaged: {reason}",
                )
            )
            await self._session.execute(
                update(Order).where(Order.id == order.id).values(status=OrderStatus.REJECTED)
            )
            await self._session.flush()
            raise ApprovalError("KILL_SWITCH_ENGAGED", f"Kill switch engaged: {reason}")

        await self._session.execute(
            update(Approval)
            .where(Approval.id == approval_id)
            .values(
                status=ApprovalStatus.APPROVED,
                decided_at=datetime.now(UTC),
                decided_by=decided_by,
                note=note,
            )
        )
        await self._session.flush()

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

        webhook_service = WebhookService(self._session)
        await webhook_service.trigger_event(
            "approval_decided",
            {
                "approval_id": str(approval_id),
                "order_id": str(order.id),
                "agent_id": str(agent.id),
                "agent_name": agent.name,
                "decision": "approved",
                "decided_by": decided_by,
            },
        )

        return await self.get_approval(approval_id) or {}

    async def deny(
        self,
        approval_id: UUID,
        decided_by: str,
        note: str | None = None,
    ) -> dict:
        """
        Deny an order.

        Returns the updated approval details.
        """
        approval = await self._get_approval_or_raise(approval_id)
        await self._check_not_decided(approval)
        await self._check_not_expired(approval)

        result = await self._session.execute(
            select(Order, Agent)
            .join(Agent, Order.agent_id == Agent.id)
            .where(Order.id == approval.order_id)
        )
        row = result.one_or_none()
        if row is None:
            raise ApprovalError("ORDER_NOT_FOUND", "Associated order not found")

        order, agent = row

        await self._session.execute(
            update(Approval)
            .where(Approval.id == approval_id)
            .values(
                status=ApprovalStatus.DENIED,
                decided_at=datetime.now(UTC),
                decided_by=decided_by,
                note=note,
            )
        )

        await self._session.execute(
            update(Order).where(Order.id == order.id).values(status=OrderStatus.REJECTED)
        )

        await self._session.flush()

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

        webhook_service = WebhookService(self._session)
        await webhook_service.trigger_event(
            "approval_decided",
            {
                "approval_id": str(approval_id),
                "order_id": str(order.id),
                "agent_id": str(agent.id),
                "agent_name": agent.name,
                "decision": "denied",
                "decided_by": decided_by,
            },
        )

        return await self.get_approval(approval_id) or {}

    async def expire_pending(self) -> int:
        """
        Expire pending approvals that have passed their expiry time.

        Returns the count of expired approvals.
        """
        now = datetime.now(UTC)

        result = await self._session.execute(
            select(Approval, Order)
            .join(Order, Approval.order_id == Order.id)
            .where(Approval.status == ApprovalStatus.PENDING)
            .where(Approval.expires_at < now)
        )
        rows = result.all()

        count = 0
        for approval, order in rows:
            await self._session.execute(
                update(Approval)
                .where(Approval.id == approval.id)
                .values(
                    status=ApprovalStatus.EXPIRED,
                    decided_at=now,
                    decided_by="system",
                    note="Approval expired",
                )
            )

            await self._session.execute(
                update(Order).where(Order.id == order.id).values(status=OrderStatus.EXPIRED)
            )

            await write_audit_entry(
                self._session,
                ActorType.SYSTEM,
                "gateway",
                "approval_decided",
                {
                    "approval_id": str(approval.id),
                    "order_id": str(order.id),
                    "decision": "expired",
                },
            )

            count += 1

        if count > 0:
            await self._session.flush()
            logger.info("approvals_expired", count=count)

        return count

    async def _get_approval_or_raise(self, approval_id: UUID) -> Approval:
        """Get approval or raise ApprovalNotFoundError."""
        result = await self._session.execute(select(Approval).where(Approval.id == approval_id))
        approval = result.scalar_one_or_none()

        if approval is None:
            raise ApprovalNotFoundError(approval_id)

        return approval

    async def _check_not_decided(self, approval: Approval) -> None:
        """Check that approval hasn't been decided."""
        status = approval.status.value if hasattr(approval.status, "value") else approval.status
        if status != "pending":
            raise ApprovalAlreadyDecidedError(approval.id, status)

    async def _check_not_expired(self, approval: Approval) -> None:
        """Check that approval hasn't expired."""
        if approval.expires_at < datetime.now(UTC):
            raise ApprovalExpiredError(approval.id)
