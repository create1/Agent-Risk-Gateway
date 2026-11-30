"""Paper-only free-tier signup.

Guarantees:
- The agent is created in paper mode with the free-tier policy.
- The policy allows only BTC/USD and ETH/USD and the caps in this module.
- One token is issued. The plaintext is returned to the caller and is not stored.
- No exchange key is collected. The shared paper account is a placeholder row.
"""

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.audit.writer import write_audit_entry
from gateway.auth.tokens import TokenInfo, create_token
from gateway.db.models import (
    ActorType,
    Agent,
    AgentMode,
    AgentPolicy,
    AgentStatus,
    AgentToken,
    Decision,
    ExchangeAccount,
    Order,
    enum_value,
)
from gateway.services.policy_loader import AgentPolicy as PolicyDocument
from gateway.services.policy_loader import PolicyRules

FREE_TIER_ACTOR = "free-tier"
FREE_TIER_EXCHANGE_ACCOUNT = "free-tier-paper"
# Placeholder path. Paper mode does not read it, and it holds no key material.
FREE_TIER_ACCOUNT_REF = "paper/free-tier"
FREE_TIER_SYMBOLS = ("BTC/USD", "ETH/USD")
FREE_TIER_ALLOCATION_USD = Decimal("100")
FREE_TIER_MAX_ORDER_NOTIONAL_USD = Decimal("25")
FREE_TIER_DAILY_NOTIONAL_CAP_USD = Decimal("100")
FREE_TIER_DAILY_LOSS_CAP_USD = Decimal("20")
FREE_TIER_MAX_POSITION_NOTIONAL_USD = Decimal("50")
FREE_TIER_MAX_OPEN_ORDERS = 2
FREE_TIER_MAX_ORDERS_PER_MINUTE = 2
FREE_TIER_PRICE_DEVIATION_BPS = 50
# Equal to the order cap, so an in-policy order does not wait on an admin.
FREE_TIER_APPROVAL_ABOVE_USD = Decimal("25")
FREE_TIER_SIGNUPS_PER_HOUR = 20
SIGNUP_WINDOW_SECONDS = 3600
MAX_TRACKED_SIGNUP_KEYS = 10000
RECENT_LIMIT = 20

_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_RESERVED_NAMES = frozenset(
    {
        "account",
        "admin",
        "api",
        "free-tier",
        "gateway",
        "operator",
        "paper",
        "root",
        "signup",
        "support",
        "system",
    }
)
_signup_hits: dict[str, list[float]] = {}


class SignupError(Exception):
    """Signup was refused. ``code`` is a stable machine label."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class SignupResult:
    """Plaintext token plus the agent it belongs to.

    ``token`` is the only copy. Callers show it once and then drop it.
    """

    agent_id: UUID
    agent_name: str
    mode: str
    token: str
    token_prefix: str
    expires_at: datetime


@dataclass(frozen=True)
class LimitView:
    """Limits safe to show on the customer page."""

    symbols: list[str]
    allocation_usd: Decimal | None
    max_order_notional_usd: Decimal | None
    daily_notional_cap_usd: Decimal | None
    daily_realized_loss_cap_usd: Decimal | None
    max_position_notional_usd: Decimal | None
    max_open_orders: int | None
    max_orders_per_minute: int | None
    allow_short: bool | None


@dataclass(frozen=True)
class CustomerOrder:
    """One recent order for the signed-in agent."""

    id: str
    created_at: datetime | None
    symbol: str
    side: str
    status: str
    notional_usd: Decimal


@dataclass(frozen=True)
class CustomerDecision:
    """One recent policy decision for the signed-in agent."""

    id: str
    created_at: datetime | None
    result: str
    symbol: str
    side: str
    amount: str
    violations: list[str]


@dataclass(frozen=True)
class CustomerAccount:
    """Mode, limits, and recent activity for one agent.

    Guarantees the rows belong to ``agent_id`` and the plaintext token is absent.
    """

    agent_id: str
    agent_name: str
    mode: str
    status: str
    policy_version: int
    policy_available: bool
    limits: LimitView
    token_prefix: str
    token_expires_at: datetime
    orders: list[CustomerOrder]
    decisions: list[CustomerDecision]


def normalize_agent_name(name: str) -> str:
    """Return the stored agent name.

    Guarantees a lowercase name of 2–32 characters that is not reserved.
    Raises SignupError when the name is not allowed.
    """
    cleaned = name.strip().lower()
    if cleaned in _RESERVED_NAMES or not _NAME_RE.fullmatch(cleaned) or cleaned.endswith("-"):
        if cleaned in _RESERVED_NAMES:
            raise SignupError("INVALID_NAME", "That name is reserved.")
        raise SignupError(
            "INVALID_NAME",
            "Use 2-32 characters: start with a letter, then letters, numbers, or hyphens.",
        )
    return cleaned


def free_tier_policy(agent_name: str) -> PolicyDocument:
    """Build the free-tier policy for ``agent_name``.

    Guarantees paper mode, only BTC/USD and ETH/USD, and the caps defined here.
    """
    normalized = normalize_agent_name(agent_name)
    return PolicyDocument(
        agent=normalized,
        mode="paper",
        exchange_account=FREE_TIER_EXCHANGE_ACCOUNT,
        allocation_usd=FREE_TIER_ALLOCATION_USD,
        rules=PolicyRules(
            allowed_symbols=list(FREE_TIER_SYMBOLS),
            allowed_sides=["buy", "sell"],
            allowed_order_types=["limit", "market"],
            max_order_notional_usd=FREE_TIER_MAX_ORDER_NOTIONAL_USD,
            daily_notional_cap_usd=FREE_TIER_DAILY_NOTIONAL_CAP_USD,
            daily_realized_loss_cap_usd=FREE_TIER_DAILY_LOSS_CAP_USD,
            max_open_orders=FREE_TIER_MAX_OPEN_ORDERS,
            max_orders_per_minute=FREE_TIER_MAX_ORDERS_PER_MINUTE,
            max_position_notional_usd=FREE_TIER_MAX_POSITION_NOTIONAL_USD,
            max_price_deviation_bps=FREE_TIER_PRICE_DEVIATION_BPS,
            require_approval_above_usd=FREE_TIER_APPROVAL_ABOVE_USD,
            allow_short=False,
        ),
    )


def limits_from_policy(policy: PolicyDocument) -> LimitView:
    """Copy the limits a customer is allowed to see."""
    rules = policy.rules
    return LimitView(
        symbols=list(rules.allowed_symbols),
        allocation_usd=policy.allocation_usd,
        max_order_notional_usd=rules.max_order_notional_usd,
        daily_notional_cap_usd=rules.daily_notional_cap_usd,
        daily_realized_loss_cap_usd=rules.daily_realized_loss_cap_usd,
        max_position_notional_usd=rules.max_position_notional_usd,
        max_open_orders=rules.max_open_orders,
        max_orders_per_minute=rules.max_orders_per_minute,
        allow_short=rules.allow_short,
    )


def free_tier_limits() -> LimitView:
    """Return the caps the signup page shows.

    Guarantees the same numbers ``free_tier_policy`` stores.
    """
    return LimitView(
        symbols=list(FREE_TIER_SYMBOLS),
        allocation_usd=FREE_TIER_ALLOCATION_USD,
        max_order_notional_usd=FREE_TIER_MAX_ORDER_NOTIONAL_USD,
        daily_notional_cap_usd=FREE_TIER_DAILY_NOTIONAL_CAP_USD,
        daily_realized_loss_cap_usd=FREE_TIER_DAILY_LOSS_CAP_USD,
        max_position_notional_usd=FREE_TIER_MAX_POSITION_NOTIONAL_USD,
        max_open_orders=FREE_TIER_MAX_OPEN_ORDERS,
        max_orders_per_minute=FREE_TIER_MAX_ORDERS_PER_MINUTE,
        allow_short=False,
    )


def empty_limits() -> LimitView:
    """Limits when a policy is missing. Nothing is treated as allowed."""
    return LimitView(
        symbols=[],
        allocation_usd=None,
        max_order_notional_usd=None,
        daily_notional_cap_usd=None,
        daily_realized_loss_cap_usd=None,
        max_position_notional_usd=None,
        max_open_orders=None,
        max_orders_per_minute=None,
        allow_short=None,
    )


def reset_signup_rates() -> None:
    """Clear the in-process signup counters. Tests use this."""
    _signup_hits.clear()


def enforce_signup_rate(client_key: str) -> None:
    """Count a signup attempt for ``client_key``.

    Guarantees a per-key hourly cap. When the tracker cannot remember another
    address, the attempt is refused.
    """
    now = time.monotonic()
    _prune_signup_rates(now)
    if client_key not in _signup_hits and len(_signup_hits) >= MAX_TRACKED_SIGNUP_KEYS:
        raise SignupError("RATE_LIMITED", "Too many signups. Try again later.")

    hits = [
        stamp for stamp in _signup_hits.get(client_key, []) if now - stamp < SIGNUP_WINDOW_SECONDS
    ]
    if len(hits) >= FREE_TIER_SIGNUPS_PER_HOUR:
        _signup_hits[client_key] = hits
        raise SignupError(
            "RATE_LIMITED",
            "Too many signups from this network. Try again later.",
        )
    hits.append(now)
    _signup_hits[client_key] = hits


def _prune_signup_rates(now: float) -> None:
    """Drop signup timestamps outside the current window."""
    cutoff = now - SIGNUP_WINDOW_SECONDS
    stale_keys: list[str] = []
    for key, hits in _signup_hits.items():
        fresh = [stamp for stamp in hits if stamp >= cutoff]
        if fresh:
            _signup_hits[key] = fresh
        else:
            stale_keys.append(key)
    for key in stale_keys:
        del _signup_hits[key]


async def signup_free_agent(session: AsyncSession, name: str) -> SignupResult:
    """Create a paper agent, apply the free-tier policy, and issue one token.

    Guarantees the stored mode is paper, the plaintext token is returned and
    not written to the policy or the audit log, and no exchange key is stored.
    """
    policy = free_tier_policy(name)
    existing = await session.execute(select(Agent).where(Agent.name == policy.agent))
    if existing.scalar_one_or_none() is not None:
        raise SignupError("NAME_TAKEN", "That name is already in use. Choose another.")

    await _ensure_paper_account(session)

    agent = Agent(
        id=uuid4(),
        name=policy.agent,
        mode=AgentMode.PAPER,
        status=AgentStatus.ACTIVE,
        policy_version=1,
    )
    session.add(agent)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise SignupError("NAME_TAKEN", "That name is already in use. Choose another.") from exc

    session.add(
        AgentPolicy(
            agent_id=agent.id,
            version=1,
            policy_json=policy.to_db_json(),
            created_by=FREE_TIER_ACTOR,
        )
    )
    scopes: list[Literal["read", "trade"]] = ["read", "trade"]
    plaintext, token_row = await create_token(session, agent.id, scopes)

    audit_payloads = [
        {
            "agent_id": str(agent.id),
            "agent_name": agent.name,
            "mode": "paper",
            "tier": FREE_TIER_ACTOR,
        },
        {
            "agent_id": str(agent.id),
            "agent_name": agent.name,
            "version": 1,
        },
        {
            "agent_id": str(agent.id),
            "agent_name": agent.name,
            "token_id": str(token_row.id),
            "prefix": token_row.prefix,
            "scopes": scopes,
            "expires_at": token_row.expires_at.isoformat(),
        },
    ]
    _refuse_plaintext_token(plaintext, policy.to_db_json(), audit_payloads)

    await write_audit_entry(
        session,
        ActorType.SYSTEM,
        FREE_TIER_ACTOR,
        "agent_created",
        audit_payloads[0],
    )
    await write_audit_entry(
        session,
        ActorType.SYSTEM,
        FREE_TIER_ACTOR,
        "policy_changed",
        audit_payloads[1],
    )
    await write_audit_entry(
        session,
        ActorType.SYSTEM,
        FREE_TIER_ACTOR,
        "token_issued",
        audit_payloads[2],
    )

    return SignupResult(
        agent_id=agent.id,
        agent_name=agent.name,
        mode="paper",
        token=plaintext,
        token_prefix=token_row.prefix,
        expires_at=token_row.expires_at,
    )


async def load_customer_account(session: AsyncSession, token_info: TokenInfo) -> CustomerAccount:
    """Load mode, limits, and recent orders and decisions for one agent.

    Guarantees every order and decision is for ``token_info.agent_id``.
    The plaintext token is not loaded.
    """
    agent_result = await session.execute(select(Agent).where(Agent.id == token_info.agent_id))
    agent = agent_result.scalar_one_or_none()
    if agent is None:
        raise SignupError("NOT_FOUND", "Agent not found.")

    token_result = await session.execute(
        select(AgentToken).where(
            AgentToken.id == token_info.token_id,
            AgentToken.agent_id == agent.id,
        )
    )
    token_row = token_result.scalar_one_or_none()
    if token_row is None:
        raise SignupError("NOT_FOUND", "Agent not found.")

    policy_result = await session.execute(
        select(AgentPolicy).where(
            AgentPolicy.agent_id == agent.id,
            AgentPolicy.version == agent.policy_version,
        )
    )
    policy_row = policy_result.scalar_one_or_none()
    limits = empty_limits()
    policy_available = False
    if policy_row is not None:
        try:
            limits = limits_from_policy(PolicyDocument.model_validate(policy_row.policy_json))
            policy_available = True
        except ValidationError:
            limits = empty_limits()
            policy_available = False

    order_result = await session.execute(
        select(Order)
        .where(Order.agent_id == agent.id)
        .order_by(Order.created_at.desc())
        .limit(RECENT_LIMIT)
    )
    orders = [
        CustomerOrder(
            id=str(row.id),
            created_at=row.created_at,
            symbol=row.symbol,
            side=enum_value(row.side),
            status=enum_value(row.status),
            notional_usd=row.notional_usd_est,
        )
        for row in order_result.scalars().all()
    ]

    decision_result = await session.execute(
        select(Decision)
        .where(Decision.agent_id == agent.id)
        .order_by(Decision.created_at.desc())
        .limit(RECENT_LIMIT)
    )
    decisions = [_decision_view(row) for row in decision_result.scalars().all()]

    return CustomerAccount(
        agent_id=str(agent.id),
        agent_name=agent.name,
        mode=enum_value(agent.mode),
        status=enum_value(agent.status),
        policy_version=agent.policy_version,
        policy_available=policy_available,
        limits=limits,
        token_prefix=token_row.prefix,
        token_expires_at=token_row.expires_at,
        orders=orders,
        decisions=decisions,
    )


def _decision_view(row: Decision) -> CustomerDecision:
    """Map one decision row into the customer page shape."""
    request = row.order_request_json if isinstance(row.order_request_json, dict) else {}
    symbol = request.get("symbol")
    side = request.get("side")
    amount = request.get("amount")
    return CustomerDecision(
        id=str(row.id),
        created_at=row.created_at,
        result=enum_value(row.result),
        symbol=symbol if isinstance(symbol, str) and symbol else "-",
        side=side if isinstance(side, str) and side else "-",
        amount=amount if isinstance(amount, str) and amount else "-",
        violations=_violation_codes(row.violations),
    )


def _violation_codes(violations: object) -> list[str]:
    """Return violation codes from a stored decision payload."""
    if not isinstance(violations, list):
        return []
    codes: list[str] = []
    for item in violations:
        if isinstance(item, dict):
            code = item.get("code")
            if isinstance(code, str) and code:
                codes.append(code)
        elif isinstance(item, str) and item:
            codes.append(item)
    return codes


def _refuse_plaintext_token(
    plaintext: str,
    policy_json: dict[str, object],
    payloads: list[dict[str, object]],
) -> None:
    """Refuse to continue if the plaintext token would be stored."""
    blobs = [json.dumps(policy_json, default=str)]
    blobs.extend(json.dumps(payload, default=str) for payload in payloads)
    for blob in blobs:
        if plaintext in blob:
            raise SignupError("INTERNAL", "Could not create the agent.")


async def _ensure_paper_account(session: AsyncSession) -> None:
    """Create the shared paper account row if it does not exist yet.

    The row has no key material. ``withdrawals_disabled_attested`` stays false.
    """
    existing = await session.execute(
        select(ExchangeAccount).where(ExchangeAccount.name == FREE_TIER_EXCHANGE_ACCOUNT)
    )
    if existing.scalar_one_or_none() is not None:
        return

    try:
        async with session.begin_nested():
            session.add(
                ExchangeAccount(
                    name=FREE_TIER_EXCHANGE_ACCOUNT,
                    exchange_id="kraken",
                    secret_ref=FREE_TIER_ACCOUNT_REF,
                    withdrawals_disabled_attested=False,
                    sandbox=True,
                )
            )
            await session.flush()
    except IntegrityError:
        again = await session.execute(
            select(ExchangeAccount).where(ExchangeAccount.name == FREE_TIER_EXCHANGE_ACCOUNT)
        )
        if again.scalar_one_or_none() is None:
            raise
