"""Free-tier signup against PostgreSQL.

The plaintext token is returned once, stored only as a hash, and the agent
stays in paper mode.
"""

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from gateway.auth.tokens import validate_token
from gateway.db.models import (
    Agent,
    AgentMode,
    AgentPolicy,
    AgentToken,
    AuditLog,
    Base,
    Decision,
    DecisionResult,
    ExchangeAccount,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    enum_value,
)
from gateway.services.free_tier import (
    FREE_TIER_ACCOUNT_REF,
    FREE_TIER_ACTOR,
    FREE_TIER_EXCHANGE_ACCOUNT,
    RECENT_LIMIT,
    SignupError,
    load_customer_account,
    reset_signup_rates,
    signup_free_agent,
)
from gateway.services.promotion import PromotionError, PromotionService

DEFAULT_URL = "postgresql+asyncpg://gateway:gateway_dev@localhost:5432/gateway"


def database_url() -> str:
    """Return the test database URL."""
    return os.environ.get("DATABASE_URL", DEFAULT_URL)


@pytest.fixture(autouse=True)
def _reset_rates() -> None:
    reset_signup_rates()


@pytest.fixture(scope="module")
def postgres_ready() -> None:
    """Skip the module when PostgreSQL is not reachable."""

    async def prepare() -> None:
        engine = create_async_engine(database_url())
        try:
            async with engine.begin() as conn:
                await conn.execute(text("SELECT 1"))
                await conn.run_sync(Base.metadata.create_all)
        finally:
            await engine.dispose()

    try:
        asyncio.run(prepare())
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {exc}")


pytestmark = pytest.mark.usefixtures("postgres_ready")


@pytest_asyncio.fixture
async def db() -> AsyncIterator[AsyncSession]:
    """Yield a session whose writes roll back with the test."""
    engine: AsyncEngine = create_async_engine(database_url())
    async with engine.connect() as conn:
        transaction = await conn.begin()
        factory = async_sessionmaker(
            bind=conn,
            class_=AsyncSession,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        session = factory()
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()
    await engine.dispose()


def _name(prefix: str) -> str:
    return f"{prefix}{uuid4().hex[:8]}"


async def test_signup_stores_a_paper_agent_and_not_the_token(db: AsyncSession) -> None:
    """The token works once, is absent from stored rows, and live promotion is refused."""
    name = _name("ft")
    result = await signup_free_agent(db, name)

    assert result.mode == "paper"
    assert result.token.startswith("gw_")
    assert result.agent_name == name

    agent = await db.get(Agent, result.agent_id)
    assert agent is not None
    assert enum_value(agent.mode) == "paper"
    assert agent.policy_version == 1

    policy = (
        await db.execute(select(AgentPolicy).where(AgentPolicy.agent_id == agent.id))
    ).scalar_one()
    assert policy.created_by == FREE_TIER_ACTOR
    assert policy.policy_json["mode"] == "paper"
    assert policy.policy_json["rules"]["allowed_symbols"] == ["BTC/USD", "ETH/USD"]
    assert result.token not in json.dumps(policy.policy_json)

    token_row = (
        await db.execute(select(AgentToken).where(AgentToken.agent_id == agent.id))
    ).scalar_one()
    assert token_row.token_hash.startswith("$argon2")
    assert result.token not in token_row.token_hash
    assert token_row.prefix == result.token_prefix

    audits = (
        await db.execute(select(AuditLog).where(AuditLog.actor_id == FREE_TIER_ACTOR))
    ).scalars()
    events = []
    for entry in audits:
        blob = json.dumps(entry.payload, default=str)
        assert result.token not in blob
        if entry.payload.get("agent_id") == str(agent.id):
            events.append(entry.event_type)
            if entry.event_type == "token_issued":
                assert entry.payload["prefix"] == result.token_prefix
                assert "token" not in entry.payload
    assert set(events) == {"agent_created", "policy_changed", "token_issued"}

    info = await validate_token(db, result.token, required_scope="read")
    assert info is not None
    assert info.agent_id == agent.id
    assert await validate_token(db, result.token + "x") is None

    account = (
        await db.execute(
            select(ExchangeAccount).where(ExchangeAccount.name == FREE_TIER_EXCHANGE_ACCOUNT)
        )
    ).scalar_one()
    assert account.secret_ref == FREE_TIER_ACCOUNT_REF
    assert account.withdrawals_disabled_attested is False
    assert result.token not in account.secret_ref

    other = await signup_free_agent(db, _name("ft"))
    accounts = (
        (
            await db.execute(
                select(ExchangeAccount).where(ExchangeAccount.name == FREE_TIER_EXCHANGE_ACCOUNT)
            )
        )
        .scalars()
        .all()
    )
    assert len(accounts) == 1

    with pytest.raises(SignupError) as taken:
        await signup_free_agent(db, name)
    assert taken.value.code == "NAME_TAKEN"

    own_order = uuid4()
    other_order = uuid4()
    await _add_order(db, agent.id, account.id, own_order, Decimal("11"))
    await _add_order(db, other.agent_id, account.id, other_order, Decimal("77"))
    oldest = await _add_decisions(db, agent.id)

    view = await load_customer_account(db, info)
    dumped = json.dumps(view, default=str)
    assert result.token not in dumped
    assert view.mode == "paper"
    assert view.limits.symbols == ["BTC/USD", "ETH/USD"]
    assert view.limits.max_order_notional_usd == Decimal("25")
    assert {order.id for order in view.orders} == {str(own_order)}
    assert len(view.decisions) == RECENT_LIMIT
    assert str(oldest) not in {row.id for row in view.decisions}

    account.withdrawals_disabled_attested = True
    await db.flush()
    with pytest.raises(PromotionError) as blocked:
        await PromotionService(db).promote_to_live(agent.id, "admin")
    assert blocked.value.code == "PAPER_ONLY"
    refreshed = await db.get(Agent, agent.id)
    assert refreshed is not None
    assert enum_value(refreshed.mode) == "paper"


async def _add_order(
    session: AsyncSession,
    agent_id: object,
    account_id: object,
    order_id: object,
    notional: Decimal,
) -> None:
    decision_id = uuid4()
    session.add(
        Decision(
            id=decision_id,
            agent_id=agent_id,
            order_request_json={
                "symbol": "BTC/USD",
                "side": "buy",
                "type": "limit",
                "amount": "0.001",
                "reason": "free-tier test",
            },
            opa_input_hash="a" * 64,
            result=DecisionResult.DENY,
            violations=[{"code": "max_order_notional"}],
            policy_version=1,
            latency_ms=1,
            created_at=datetime.now(UTC),
        )
    )
    await session.flush()
    session.add(
        Order(
            id=order_id,
            agent_id=agent_id,
            exchange_account_id=account_id,
            mode=AgentMode.PAPER,
            client_order_id=f"cid-{order_id}",
            symbol="BTC/USD",
            side=OrderSide.BUY,
            type=OrderType.LIMIT,
            amount=Decimal("0.001"),
            price=Decimal("100"),
            notional_usd_est=notional,
            status=OrderStatus.REJECTED,
            filled_amount=Decimal("0"),
            fee_usd=Decimal("0"),
            reason="free-tier test",
            decision_id=decision_id,
            created_at=datetime.now(UTC),
        )
    )
    await session.flush()


async def _add_decisions(session: AsyncSession, agent_id: object) -> object:
    """Insert one extra decision so the page keeps only the newest pageful."""
    base = datetime.now(UTC)
    oldest = uuid4()
    for offset in range(RECENT_LIMIT + 1):
        session.add(
            Decision(
                id=oldest if offset == 0 else uuid4(),
                agent_id=agent_id,
                order_request_json={
                    "symbol": "ETH/USD",
                    "side": "sell",
                    "type": "market",
                    "amount": "0.01",
                    "reason": "history",
                },
                opa_input_hash="b" * 64,
                result=DecisionResult.ALLOW,
                violations=[],
                policy_version=1,
                latency_ms=1,
                created_at=base + timedelta(seconds=offset),
            )
        )
    await session.flush()
    return oldest


def _token_from(html: str) -> str:
    match = re.search(r'id="agent-token"[^>]*value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def test_signup_page_shows_the_token_once_and_the_account_page_uses_it() -> None:
    """A person signs up, sees the token once, and opens the customer page with it."""
    from gateway.main import app

    name = _name("ft")
    secret = "supersecretvalue"
    try:
        with TestClient(app) as client:
            created = client.post(
                "/signup",
                data={"name": name, "mode": "live", "api_key": secret},
            )
            assert created.status_code == 200
            token = _token_from(created.text)
            assert created.text.count(token) == 1
            assert "Save this token now. It cannot be shown again." in created.text
            assert re.search(r'id="agent-mode"[^>]*>paper<', created.text)
            assert secret not in created.text
            assert "no-store" in created.headers["cache-control"]
            cookie = created.headers["set-cookie"].lower()
            assert "httponly" in cookie
            assert "samesite=strict" in cookie
            assert "path=/account" in cookie

            page = client.get("/account")
            assert page.status_code == 200
            assert token not in page.text
            assert "BTC/USD" in page.text
            assert "ETH/USD" in page.text
            assert "$25.00" in page.text
            assert "$100.00" in page.text
            assert re.search(r'id="agent-mode"[^>]*>paper<', page.text)
            assert "No orders yet" in page.text
            assert "Promote" not in page.text
            assert secret not in page.text

            again = client.get("/signup")
            assert token not in again.text

            taken = client.post("/signup", data={"name": name})
            assert taken.status_code == 409
            assert 'id="agent-token"' not in taken.text

        with TestClient(app) as fresh:
            bearer = fresh.get("/account", headers={"Authorization": f"Bearer {token}"})
            assert bearer.status_code == 200
            assert token not in bearer.text
            assert name in bearer.text

            missing = fresh.get("/account")
            assert missing.status_code == 200
            assert 'name="token"' in missing.text

            bad = "gw_" + "b" * 40
            rejected = fresh.get("/account", headers={"Authorization": f"Bearer {bad}"})
            assert rejected.status_code == 401
            assert bad not in rejected.text

            pasted = fresh.post("/account", data={"token": token}, follow_redirects=False)
            assert pasted.status_code == 303
            assert pasted.headers["location"] == "/account"
            assert token in pasted.headers["set-cookie"]

            dashboard = fresh.get("/dashboard", follow_redirects=False)
            assert dashboard.status_code == 302
            assert dashboard.headers["location"] == "/dashboard/login"

        mode, token_hash, audit_blob, secret_refs = asyncio.run(_stored(name))
        assert mode == "paper"
        assert token not in token_hash
        assert token not in audit_blob
        assert secret not in audit_blob
        assert secret not in " ".join(secret_refs)
        assert FREE_TIER_ACCOUNT_REF in secret_refs
    finally:
        asyncio.run(_cleanup(name))


def test_second_signup_from_one_address_can_be_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    """The signup route uses the in-process cap."""
    from gateway.main import app

    monkeypatch.setattr("gateway.services.free_tier.FREE_TIER_SIGNUPS_PER_HOUR", 1)
    first = _name("ft")
    second = _name("ft")
    try:
        with TestClient(app) as client:
            created = client.post("/signup", data={"name": first})
            assert created.status_code == 200
            limited = client.post("/signup", data={"name": second})
            assert limited.status_code == 429
            assert 'id="agent-token"' not in limited.text
    finally:
        asyncio.run(_cleanup(first))
        asyncio.run(_cleanup(second))


async def _stored(name: str) -> tuple[str, str, str, list[str]]:
    engine = create_async_engine(database_url())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            agent = (await session.execute(select(Agent).where(Agent.name == name))).scalar_one()
            token_row = (
                await session.execute(select(AgentToken).where(AgentToken.agent_id == agent.id))
            ).scalar_one()
            audits = (
                await session.execute(select(AuditLog).where(AuditLog.actor_id == FREE_TIER_ACTOR))
            ).scalars()
            blob = "\n".join(json.dumps(entry.payload, default=str) for entry in audits)
            accounts = (await session.execute(select(ExchangeAccount))).scalars()
            refs = [row.secret_ref for row in accounts]
            return enum_value(agent.mode), token_row.token_hash, blob, refs
    finally:
        await engine.dispose()


async def _cleanup(name: str) -> None:
    engine = create_async_engine(database_url())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            agent = (
                await session.execute(select(Agent).where(Agent.name == name))
            ).scalar_one_or_none()
            if agent is None:
                return
            await session.execute(delete(Order).where(Order.agent_id == agent.id))
            await session.execute(delete(Decision).where(Decision.agent_id == agent.id))
            await session.execute(delete(AgentToken).where(AgentToken.agent_id == agent.id))
            await session.execute(delete(AgentPolicy).where(AgentPolicy.agent_id == agent.id))
            await session.execute(delete(Agent).where(Agent.id == agent.id))
            await session.commit()
    finally:
        await engine.dispose()
