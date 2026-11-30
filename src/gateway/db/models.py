"""SQLAlchemy database models."""
# ruff: noqa: A003

from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Optional
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base class for all models."""

    pass


class AgentMode(str, Enum):
    """Agent trading mode."""

    PAPER = "paper"
    LIVE = "live"


class AgentStatus(str, Enum):
    """Agent status."""

    ACTIVE = "active"
    KILLED = "killed"
    DISABLED = "disabled"


class OrderStatus(str, Enum):
    """Order status."""

    PENDING_APPROVAL = "pending_approval"
    REJECTED = "rejected"
    SUBMITTED = "submitted"
    OPEN = "open"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    EXPIRED = "expired"
    ERROR = "error"


class OrderType(str, Enum):
    """Order type."""

    MARKET = "market"
    LIMIT = "limit"


class OrderSide(str, Enum):
    """Order side."""

    BUY = "buy"
    SELL = "sell"


class ApprovalStatus(str, Enum):
    """Approval status."""

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"


class KillSwitchScope(str, Enum):
    """Kill switch scope."""

    GLOBAL = "global"
    AGENT = "agent"


class DecisionResult(str, Enum):
    """Policy decision result."""

    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class ActorType(str, Enum):
    """Audit log actor type."""

    AGENT = "agent"
    ADMIN = "admin"
    SYSTEM = "system"


class Agent(Base):
    """Trading agent."""

    __tablename__ = "agents"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    name: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    mode: Mapped[AgentMode] = mapped_column(String(10), nullable=False, default=AgentMode.PAPER)
    status: Mapped[AgentStatus] = mapped_column(
        String(20), nullable=False, default=AgentStatus.ACTIVE
    )
    policy_version: Mapped[int] = mapped_column(nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=datetime.utcnow,
    )

    tokens: Mapped[list["AgentToken"]] = relationship(back_populates="agent")
    policies: Mapped[list["AgentPolicy"]] = relationship(back_populates="agent")
    orders: Mapped[list["Order"]] = relationship(back_populates="agent")
    positions: Mapped[list["Position"]] = relationship(back_populates="agent")
    paper_balances: Mapped[list["PaperBalance"]] = relationship(back_populates="agent")
    decisions: Mapped[list["Decision"]] = relationship(back_populates="agent")


class AgentPolicy(Base):
    """Immutable policy version for an agent."""

    __tablename__ = "agent_policies"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("agents.id"), nullable=False
    )
    version: Mapped[int] = mapped_column(nullable=False)
    policy_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    created_by: Mapped[str | None] = mapped_column(String(255))

    agent: Mapped[Agent] = relationship(back_populates="policies")

    __table_args__ = (
        UniqueConstraint("agent_id", "version", name="uq_agent_policy_version"),
        Index("ix_agent_policies_agent_version", "agent_id", "version"),
    )


class AgentToken(Base):
    """Agent authentication token."""

    __tablename__ = "agent_tokens"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("agents.id"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    prefix: Mapped[str] = mapped_column(String(8), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    agent: Mapped[Agent] = relationship(back_populates="tokens")

    __table_args__ = (Index("ix_agent_tokens_prefix", "prefix"),)


class ExchangeAccount(Base):
    """Exchange account configuration."""

    __tablename__ = "exchange_accounts"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    name: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    exchange_id: Mapped[str] = mapped_column(String(50), nullable=False)
    secret_ref: Mapped[str] = mapped_column(String(500), nullable=False)
    withdrawals_disabled_attested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    sandbox: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    orders: Mapped[list["Order"]] = relationship(back_populates="exchange_account")


class Order(Base):
    """Trading order."""

    __tablename__ = "orders"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("agents.id"), nullable=False
    )
    exchange_account_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("exchange_accounts.id"), nullable=False
    )
    mode: Mapped[AgentMode] = mapped_column(String(10), nullable=False)
    client_order_id: Mapped[str] = mapped_column(String(255), nullable=False)
    exchange_order_id: Mapped[str | None] = mapped_column(String(255))
    symbol: Mapped[str] = mapped_column(String(50), nullable=False)
    side: Mapped[OrderSide] = mapped_column(String(10), nullable=False)
    type: Mapped[OrderType] = mapped_column(String(10), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    notional_usd_est: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    status: Mapped[OrderStatus] = mapped_column(String(20), nullable=False)
    filled_amount: Mapped[Decimal] = mapped_column(
        Numeric(38, 18), nullable=False, default=Decimal("0")
    )
    avg_fill_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    fee_usd: Mapped[Decimal] = mapped_column(
        Numeric(38, 18), nullable=False, default=Decimal("0")
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    decision_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("decisions.id"), nullable=False
    )
    approval_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("approvals.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=datetime.utcnow,
    )

    agent: Mapped[Agent] = relationship(back_populates="orders")
    exchange_account: Mapped[ExchangeAccount] = relationship(back_populates="orders")
    decision: Mapped["Decision"] = relationship(back_populates="order")
    approval: Mapped[Optional["Approval"]] = relationship(back_populates="order")
    fills: Mapped[list["Fill"]] = relationship(back_populates="order")

    __table_args__ = (
        UniqueConstraint("agent_id", "client_order_id", name="uq_agent_client_order_id"),
        Index("ix_orders_agent_status", "agent_id", "status"),
        Index("ix_orders_created_at", "created_at"),
        CheckConstraint("amount > 0", name="ck_orders_positive_amount"),
        CheckConstraint(
            "price IS NULL OR price > 0", name="ck_orders_positive_price"
        ),
        CheckConstraint("notional_usd_est >= 0", name="ck_orders_nonneg_notional"),
        CheckConstraint("filled_amount >= 0", name="ck_orders_nonneg_filled"),
        CheckConstraint("fee_usd >= 0", name="ck_orders_nonneg_fee"),
    )


class Fill(Base):
    """Order fill record."""

    __tablename__ = "fills"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    order_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("orders.id"), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    fee: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    fee_currency: Mapped[str] = mapped_column(String(20), nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    exchange_trade_id: Mapped[str | None] = mapped_column(String(255))

    order: Mapped[Order] = relationship(back_populates="fills")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_fills_positive_amount"),
        CheckConstraint("price > 0", name="ck_fills_positive_price"),
        CheckConstraint("fee >= 0", name="ck_fills_nonneg_fee"),
    )


class Position(Base):
    """Agent position per symbol per mode."""

    __tablename__ = "positions"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("agents.id"), nullable=False
    )
    mode: Mapped[AgentMode] = mapped_column(String(10), nullable=False)
    symbol: Mapped[str] = mapped_column(String(50), nullable=False)
    qty: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False, default=Decimal("0"))
    avg_cost: Mapped[Decimal] = mapped_column(
        Numeric(38, 18), nullable=False, default=Decimal("0")
    )
    realized_pnl_usd_today: Mapped[Decimal] = mapped_column(
        Numeric(38, 18), nullable=False, default=Decimal("0")
    )
    realized_pnl_usd_total: Mapped[Decimal] = mapped_column(
        Numeric(38, 18), nullable=False, default=Decimal("0")
    )
    day: Mapped[datetime] = mapped_column(Date, nullable=False)

    agent: Mapped[Agent] = relationship(back_populates="positions")

    __table_args__ = (
        UniqueConstraint("agent_id", "mode", "symbol", "day", name="uq_position"),
        Index("ix_positions_agent_mode_day", "agent_id", "mode", "day"),
    )


class PaperBalance(Base):
    """Paper trading balance per agent per currency."""

    __tablename__ = "paper_balances"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("agents.id"), nullable=False
    )
    currency: Mapped[str] = mapped_column(String(20), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)

    agent: Mapped[Agent] = relationship(back_populates="paper_balances")

    __table_args__ = (
        UniqueConstraint("agent_id", "currency", name="uq_paper_balance"),
        CheckConstraint("amount >= 0", name="ck_paper_balance_nonneg"),
    )


class Approval(Base):
    """Order approval request."""

    __tablename__ = "approvals"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    order_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    status: Mapped[ApprovalStatus] = mapped_column(
        String(20), nullable=False, default=ApprovalStatus.PENDING
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(Text)

    order: Mapped[Order | None] = relationship(back_populates="approval")


class KillSwitch(Base):
    """Kill switch state."""

    __tablename__ = "kill_switch"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    scope: Mapped[KillSwitchScope] = mapped_column(String(10), nullable=False)
    agent_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("agents.id")
    )
    engaged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    engaged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    engaged_by: Mapped[str | None] = mapped_column(String(255))
    reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("scope", "agent_id", name="uq_kill_switch_scope"),
        CheckConstraint(
            "(scope = 'global' AND agent_id IS NULL) OR (scope = 'agent' AND agent_id IS NOT NULL)",
            name="ck_kill_switch_scope_agent",
        ),
    )


class Decision(Base):
    """Policy decision record."""

    __tablename__ = "decisions"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("agents.id"), nullable=False
    )
    order_request_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    opa_input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[DecisionResult] = mapped_column(String(20), nullable=False)
    violations: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    policy_version: Mapped[int] = mapped_column(nullable=False)
    latency_ms: Mapped[int] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    agent: Mapped[Agent] = relationship(back_populates="decisions")
    order: Mapped[Order | None] = relationship(back_populates="decision")

    __table_args__ = (Index("ix_decisions_created_at", "created_at"),)


class AuditLog(Base):
    """Append-only, hash-chained audit log."""

    __tablename__ = "audit_log"

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    actor_type: Mapped[ActorType] = mapped_column(String(10), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    prev_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)

    __table_args__ = (
        Index("ix_audit_log_ts", "ts"),
        Index("ix_audit_log_actor", "actor_type", "actor_id"),
        Index("ix_audit_log_event_type", "event_type"),
    )


class AdminUser(Base):
    """Admin user for dashboard access."""

    __tablename__ = "admin_users"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    username: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=datetime.utcnow,
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    sessions: Mapped[list["AdminSession"]] = relationship(back_populates="admin_user")

    __table_args__ = (Index("ix_admin_users_username", "username"),)


class AdminSession(Base):
    """Admin session for dashboard."""

    __tablename__ = "admin_sessions"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    admin_user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("admin_users.id"), nullable=False
    )
    session_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip_address: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str | None] = mapped_column(Text)

    admin_user: Mapped[AdminUser] = relationship(back_populates="sessions")

    __table_args__ = (Index("ix_admin_sessions_admin_user_id", "admin_user_id"),)


class WebhookEventType(str, Enum):
    """Webhook event types."""

    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_DECIDED = "approval_decided"
    KILL_ENGAGED = "kill_engaged"
    KILL_RELEASED = "kill_released"


class Webhook(Base):
    """Webhook configuration for notifications."""

    __tablename__ = "webhooks"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    name: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    events: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    secret: Mapped[str | None] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=datetime.utcnow,
    )
    last_triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status_code: Mapped[int | None] = mapped_column()

    __table_args__ = (Index("ix_webhooks_enabled", "enabled"),)


class UsageStats(Base):
    """Anonymous usage statistics (opt-in, counts only).
    
    Privacy: This table stores only anonymous counts. No symbols, amounts,
    prices, agent identifiers, or exchange keys are stored.
    """

    __tablename__ = "usage_stats"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    orders_checked: Mapped[int] = mapped_column(nullable=False, default=0)
    orders_allowed: Mapped[int] = mapped_column(nullable=False, default=0)
    orders_denied: Mapped[int] = mapped_column(nullable=False, default=0)
    orders_pending_approval: Mapped[int] = mapped_column(nullable=False, default=0)
    denial_counts_by_code: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    policy_unavailable_count: Mapped[int] = mapped_column(nullable=False, default=0)
    exchange_error_count: Mapped[int] = mapped_column(nullable=False, default=0)
    approvals_approved: Mapped[int] = mapped_column(nullable=False, default=0)
    approvals_denied: Mapped[int] = mapped_column(nullable=False, default=0)
    approvals_expired: Mapped[int] = mapped_column(nullable=False, default=0)
    kill_switch_engaged_count: Mapped[int] = mapped_column(nullable=False, default=0)
    period_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    __table_args__ = (Index("ix_usage_stats_period", "period_start", "period_end"),)
