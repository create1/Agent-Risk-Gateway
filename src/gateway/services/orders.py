"""
Order pipeline service.

This is the SINGLE code path for all order creation.
No other module may call an adapter's create_order method.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

import redis.asyncio as redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.audit.writer import write_audit_entry
from gateway.auth.tokens import TokenInfo
from gateway.db.models import (
    ActorType,
    Agent,
    AgentMode,
    AgentPolicy,
    Approval,
    ApprovalStatus,
    Decision,
    DecisionResult,
    ExchangeAccount,
    Order,
    OrderStatus,
    OrderType,
    OrderSide,
)
from gateway.exchanges.adapter import ExchangeAdapter, ExchangeError
from gateway.logging import get_logger
from gateway.redaction import redact
from gateway.services.killswitch import KillSwitchService
from gateway.services.policy_client import OPAClient, PolicyUnavailableError
from gateway.services.policy_loader import load_policy_from_dict
from gateway.services.pricing import PricingService, PriceUnavailableError
from gateway.services.state import StateService
from gateway.settings import get_settings

logger = get_logger(__name__)


class OrderError(Exception):
    """Base class for order errors."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(message)


class UnauthorizedError(OrderError):
    """Authentication failed."""

    def __init__(self, message: str = "Unauthorized"):
        super().__init__("UNAUTHORIZED", message)


class ForbiddenScopeError(OrderError):
    """Token lacks required scope."""

    def __init__(self, required: str):
        super().__init__("FORBIDDEN_SCOPE", f"Token lacks required scope: {required}")


class InvalidOrderError(OrderError):
    """Order parameters invalid."""

    def __init__(self, message: str, details: dict | None = None):
        super().__init__("INVALID_ORDER", message, details)


class PolicyDeniedError(OrderError):
    """Order denied by policy."""

    def __init__(self, violations: list[dict]):
        super().__init__(
            "POLICY_DENIED",
            "Order denied by policy",
            {"violations": violations},
        )


class PendingApprovalError(OrderError):
    """Order requires approval."""

    def __init__(self, approval_id: UUID, expires_at: datetime):
        super().__init__(
            "PENDING_APPROVAL",
            "Order requires approval",
            {"approval_id": str(approval_id), "expires_at": expires_at.isoformat()},
        )


class KillSwitchEngagedError(OrderError):
    """Kill switch is engaged."""

    def __init__(self, reason: str | None = None):
        super().__init__(
            "KILL_SWITCH_ENGAGED",
            reason or "Kill switch is engaged",
        )


class RateLimitedError(OrderError):
    """Rate limit exceeded."""

    def __init__(self, message: str = "Rate limit exceeded"):
        super().__init__("RATE_LIMITED", message)


class PriceUnavailableOrderError(OrderError):
    """Price unavailable."""

    def __init__(self, message: str):
        super().__init__("PRICE_UNAVAILABLE", message)


class PolicyUnavailableOrderError(OrderError):
    """Policy engine unavailable."""

    def __init__(self, message: str = "Policy engine unavailable"):
        super().__init__("POLICY_UNAVAILABLE", message)


class ExchangeOrderError(OrderError):
    """Exchange error."""

    def __init__(self, message: str):
        super().__init__("EXCHANGE_ERROR", redact(message))


@dataclass
class OrderRequest:
    """Order request from agent."""

    symbol: str
    side: Literal["buy", "sell"]
    type: Literal["market", "limit"]
    amount: Decimal
    price: Decimal | None
    reason: str
    client_order_id: str | None = None


@dataclass
class OrderResponse:
    """Order response to agent."""

    order_id: UUID
    client_order_id: str
    status: str
    symbol: str
    side: str
    type: str
    amount: Decimal
    price: Decimal | None
    notional_usd: Decimal
    filled_amount: Decimal
    avg_fill_price: Decimal | None
    created_at: datetime
    approval_id: UUID | None = None
    approval_expires_at: datetime | None = None


class OrderService:
    """
    The single code path for order creation.

    Implements the order pipeline from §6 of the spec.
    """

    def __init__(
        self,
        session: AsyncSession,
        adapter: ExchangeAdapter,
        opa_client: OPAClient,
        redis_client: redis.Redis | None = None,
    ) -> None:
        """
        Initialize order service.

        Args:
            session: Database session
            adapter: Exchange adapter (paper or live)
            opa_client: OPA client for policy evaluation
            redis_client: Redis client for rate limiting
        """
        self._session = session
        self._adapter = adapter
        self._opa = opa_client
        self._redis = redis_client
        self._settings = get_settings()

        self._killswitch = KillSwitchService(session, redis_client)
        self._state = StateService(session, redis_client)
        self._pricing = PricingService(adapter)

    async def submit_order(
        self,
        token: TokenInfo,
        request: OrderRequest,
        approved: bool = False,
        approval_id: UUID | None = None,
    ) -> OrderResponse:
        """
        Submit an order through the pipeline.

        This is the ONLY method that should lead to order creation.

        Args:
            token: Validated agent token
            request: Order request
            approved: Whether the order has been approved
            approval_id: Approval ID if approved

        Returns:
            OrderResponse with order details

        Raises:
            Various OrderError subclasses on failure
        """
        agent = await self._get_agent(token.agent_id)
        if agent is None:
            await self._audit_auth_failed(token, "Agent not found")
            raise UnauthorizedError("Agent not found")

        if agent.status.value != "active":
            await self._audit_auth_failed(token, f"Agent status: {agent.status.value}")
            raise UnauthorizedError(f"Agent is {agent.status.value}")

        self._validate_request(request)

        existing = await self._check_idempotency(agent.id, request.client_order_id)
        if existing:
            return self._order_to_response(existing)

        await self._check_kill_switch(agent.id)

        market = await self._adapter.get_market(request.symbol)
        if market is None:
            raise InvalidOrderError(f"Unknown symbol: {request.symbol}")

        if market.min_amount and request.amount < market.min_amount:
            raise InvalidOrderError(f"Amount below minimum: {market.min_amount}")

        if market.max_amount and request.amount > market.max_amount:
            raise InvalidOrderError(f"Amount above maximum: {market.max_amount}")

        try:
            notional_usd, exec_price = await self._pricing.get_order_notional_usd(
                request.symbol,
                request.side,
                request.type,
                request.amount,
                request.price,
            )
            mid_price = await self._pricing.get_mid_price(request.symbol)
        except PriceUnavailableError as e:
            raise PriceUnavailableOrderError(str(e)) from e

        policy = await self._get_agent_policy(agent)
        if policy is None:
            raise PolicyUnavailableOrderError("No policy configured for agent")

        state = await self._state.get_agent_state(
            agent.id,
            AgentMode(agent.mode.value if hasattr(agent.mode, "value") else agent.mode),
            request.symbol,
        )

        try:
            decision = await self._opa.evaluate_order(
                agent_id=str(agent.id),
                agent_mode=agent.mode.value if hasattr(agent.mode, "value") else agent.mode,
                policy=policy.to_opa_policy(),
                order={
                    "symbol": request.symbol,
                    "side": request.side,
                    "type": request.type,
                    "amount": str(request.amount),
                    "price": str(request.price) if request.price else None,
                    "notional_usd": str(notional_usd),
                    "mid_price": str(mid_price),
                },
                state=state,
                approved=approved,
            )
        except PolicyUnavailableError as e:
            raise PolicyUnavailableOrderError(str(e)) from e

        decision_record = Decision(
            agent_id=agent.id,
            order_request_json={
                "symbol": request.symbol,
                "side": request.side,
                "type": request.type,
                "amount": str(request.amount),
                "price": str(request.price) if request.price else None,
                "reason": request.reason,
                "client_order_id": request.client_order_id,
            },
            opa_input_hash=decision.input_hash,
            result=DecisionResult(decision.result),
            violations=decision.violations,
            policy_version=agent.policy_version,
            latency_ms=decision.latency_ms,
        )
        self._session.add(decision_record)
        await self._session.flush()

        await write_audit_entry(
            self._session,
            ActorType.AGENT,
            str(agent.id),
            "decision",
            {
                "decision_id": str(decision_record.id),
                "result": decision.result,
                "violations": decision.violations,
                "order_symbol": request.symbol,
                "order_side": request.side,
                "order_notional_usd": str(notional_usd),
            },
        )

        client_order_id = request.client_order_id or str(uuid4())

        exchange_account = await self._get_exchange_account(agent, policy)
        if exchange_account is None:
            raise InvalidOrderError("No exchange account configured")

        if decision.result == "deny":
            order = Order(
                agent_id=agent.id,
                exchange_account_id=exchange_account.id,
                mode=agent.mode,
                client_order_id=client_order_id,
                symbol=request.symbol,
                side=OrderSide(request.side),
                type=OrderType(request.type),
                amount=request.amount,
                price=request.price,
                notional_usd_est=notional_usd,
                status=OrderStatus.REJECTED,
                filled_amount=Decimal("0"),
                fee_usd=Decimal("0"),
                reason=request.reason,
                decision_id=decision_record.id,
            )
            self._session.add(order)
            await self._session.flush()
            raise PolicyDeniedError(decision.violations)

        if decision.result == "require_approval":
            order = Order(
                agent_id=agent.id,
                exchange_account_id=exchange_account.id,
                mode=agent.mode,
                client_order_id=client_order_id,
                symbol=request.symbol,
                side=OrderSide(request.side),
                type=OrderType(request.type),
                amount=request.amount,
                price=request.price,
                notional_usd_est=notional_usd,
                status=OrderStatus.PENDING_APPROVAL,
                filled_amount=Decimal("0"),
                fee_usd=Decimal("0"),
                reason=request.reason,
                decision_id=decision_record.id,
            )
            self._session.add(order)
            await self._session.flush()

            approval = Approval(
                order_id=order.id,
                status=ApprovalStatus.PENDING,
                expires_at=datetime.now(timezone.utc)
                + timedelta(minutes=self._settings.approval_expiry_minutes),
            )
            self._session.add(approval)
            await self._session.flush()

            order.approval_id = approval.id
            await self._session.flush()

            await write_audit_entry(
                self._session,
                ActorType.SYSTEM,
                "gateway",
                "approval_requested",
                {
                    "order_id": str(order.id),
                    "approval_id": str(approval.id),
                    "expires_at": approval.expires_at.isoformat(),
                },
            )

            raise PendingApprovalError(approval.id, approval.expires_at)

        engaged, reason = await self._killswitch.check_postgres_authoritative(agent.id)
        if engaged:
            raise KillSwitchEngagedError(reason)

        try:
            result = await self._adapter.create_order(
                symbol=request.symbol,
                side=request.side,
                order_type=request.type,
                amount=request.amount,
                price=request.price,
                client_order_id=client_order_id,
            )
        except ExchangeError as e:
            order = Order(
                agent_id=agent.id,
                exchange_account_id=exchange_account.id,
                mode=agent.mode,
                client_order_id=client_order_id,
                symbol=request.symbol,
                side=OrderSide(request.side),
                type=OrderType(request.type),
                amount=request.amount,
                price=request.price,
                notional_usd_est=notional_usd,
                status=OrderStatus.ERROR,
                filled_amount=Decimal("0"),
                fee_usd=Decimal("0"),
                reason=request.reason,
                decision_id=decision_record.id,
                approval_id=approval_id,
            )
            self._session.add(order)
            await self._session.flush()
            raise ExchangeOrderError(str(e)) from e

        status = self._map_order_status(result.status)

        order = Order(
            agent_id=agent.id,
            exchange_account_id=exchange_account.id,
            mode=agent.mode,
            client_order_id=client_order_id,
            exchange_order_id=result.exchange_order_id,
            symbol=request.symbol,
            side=OrderSide(request.side),
            type=OrderType(request.type),
            amount=request.amount,
            price=request.price,
            notional_usd_est=notional_usd,
            status=status,
            filled_amount=result.filled_amount,
            avg_fill_price=result.avg_fill_price,
            fee_usd=result.fee if result.fee_currency in self._settings.usd_equivalents else Decimal("0"),
            reason=request.reason,
            decision_id=decision_record.id,
            approval_id=approval_id,
        )
        self._session.add(order)
        await self._session.flush()

        await write_audit_entry(
            self._session,
            ActorType.AGENT,
            str(agent.id),
            "order_submitted",
            {
                "order_id": str(order.id),
                "exchange_order_id": result.exchange_order_id,
                "symbol": request.symbol,
                "side": request.side,
                "type": request.type,
                "amount": str(request.amount),
                "price": str(request.price) if request.price else None,
                "notional_usd": str(notional_usd),
                "status": status.value,
            },
        )

        await self._state.record_order_submitted(str(agent.id))

        return self._order_to_response(order)

    async def _get_agent(self, agent_id: UUID) -> Agent | None:
        """Get agent by ID."""
        result = await self._session.execute(select(Agent).where(Agent.id == agent_id))
        return result.scalar_one_or_none()

    async def _get_agent_policy(self, agent: Agent) -> "AgentPolicy | None":
        """Get the active policy for an agent."""
        from gateway.services.policy_loader import AgentPolicy as PolicyModel

        result = await self._session.execute(
            select(AgentPolicy)
            .where(AgentPolicy.agent_id == agent.id)
            .where(AgentPolicy.version == agent.policy_version)
        )
        policy_record = result.scalar_one_or_none()

        if policy_record is None:
            return None

        return load_policy_from_dict(policy_record.policy_json)

    async def _get_exchange_account(
        self,
        agent: Agent,
        policy: "AgentPolicy",
    ) -> ExchangeAccount | None:
        """Get the exchange account for the agent."""
        from gateway.services.policy_loader import AgentPolicy as PolicyModel

        result = await self._session.execute(
            select(ExchangeAccount).where(
                ExchangeAccount.name == policy.exchange_account
            )
        )
        return result.scalar_one_or_none()

    def _validate_request(self, request: OrderRequest) -> None:
        """Validate order request."""
        if request.side not in ("buy", "sell"):
            raise InvalidOrderError(f"Invalid side: {request.side}")

        if request.type not in ("market", "limit"):
            raise InvalidOrderError(f"Invalid type: {request.type}")

        if request.amount <= 0:
            raise InvalidOrderError("Amount must be positive")

        if request.type == "limit" and request.price is None:
            raise InvalidOrderError("Limit orders require a price")

        if request.price is not None and request.price <= 0:
            raise InvalidOrderError("Price must be positive")

        if not request.reason or len(request.reason) < 1:
            raise InvalidOrderError("Reason is required (1-500 chars)")

        if len(request.reason) > 500:
            raise InvalidOrderError("Reason too long (max 500 chars)")

    async def _check_idempotency(
        self,
        agent_id: UUID,
        client_order_id: str | None,
    ) -> Order | None:
        """Check for existing order with same client_order_id."""
        if client_order_id is None:
            return None

        result = await self._session.execute(
            select(Order).where(
                Order.agent_id == agent_id,
                Order.client_order_id == client_order_id,
            )
        )
        return result.scalar_one_or_none()

    async def _check_kill_switch(self, agent_id: UUID) -> None:
        """Check kill switch state."""
        engaged, reason = await self._killswitch.is_engaged(agent_id)
        if engaged:
            raise KillSwitchEngagedError(reason)

    async def _audit_auth_failed(self, token: TokenInfo, reason: str) -> None:
        """Audit authentication failure."""
        await write_audit_entry(
            self._session,
            ActorType.AGENT,
            str(token.agent_id),
            "auth_failed",
            {"reason": reason, "token_prefix": token.scopes},
        )

    def _map_order_status(self, exchange_status: str) -> OrderStatus:
        """Map exchange status to our status."""
        mapping = {
            "open": OrderStatus.OPEN,
            "closed": OrderStatus.FILLED,
            "canceled": OrderStatus.CANCELED,
            "expired": OrderStatus.EXPIRED,
            "partially_filled": OrderStatus.PARTIALLY_FILLED,
        }
        return mapping.get(exchange_status, OrderStatus.SUBMITTED)

    def _order_to_response(self, order: Order) -> OrderResponse:
        """Convert order model to response."""
        return OrderResponse(
            order_id=order.id,
            client_order_id=order.client_order_id,
            status=order.status.value if hasattr(order.status, "value") else order.status,
            symbol=order.symbol,
            side=order.side.value if hasattr(order.side, "value") else order.side,
            type=order.type.value if hasattr(order.type, "value") else order.type,
            amount=order.amount,
            price=order.price,
            notional_usd=order.notional_usd_est,
            filled_amount=order.filled_amount,
            avg_fill_price=order.avg_fill_price,
            created_at=order.created_at,
            approval_id=order.approval_id,
        )
