"""Pytest fixtures for gateway tests."""

import asyncio
from decimal import Decimal
from typing import AsyncGenerator
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from gateway.db.models import Base, Agent, AgentMode, AgentStatus, AgentPolicy, KillSwitch, KillSwitchScope


@pytest.fixture(scope="session")
def event_loop():
    """Create an instance of the default event loop for each test case."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """Create an in-memory SQLite database for testing."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        echo=False,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    session = factory()
    try:
        yield session
        await session.commit()
    finally:
        await session.close()
        await engine.dispose()


@pytest_asyncio.fixture
async def test_session(db_session: AsyncSession) -> AsyncSession:
    """Alias for db_session for cleaner test signatures."""
    return db_session


@pytest_asyncio.fixture
async def test_agent(db_session: AsyncSession) -> Agent:
    """Create a test agent."""
    agent = Agent(
        id=uuid4(),
        name="test-agent",
        mode=AgentMode.PAPER,
        status=AgentStatus.ACTIVE,
        policy_version=1,
    )
    db_session.add(agent)

    policy = AgentPolicy(
        agent_id=agent.id,
        version=1,
        policy_json={
            "agent": "test-agent",
            "mode": "paper",
            "exchange_account": "test-account",
            "allocation_usd": "2000",
            "rules": {
                "allowed_symbols": ["BTC/USD", "ETH/USD"],
                "allowed_sides": ["buy", "sell"],
                "allowed_order_types": ["limit", "market"],
                "max_order_notional_usd": "500",
                "daily_notional_cap_usd": "2000",
                "daily_realized_loss_cap_usd": "100",
                "max_open_orders": 5,
                "max_orders_per_minute": 6,
                "max_position_notional_usd": "1000",
                "max_price_deviation_bps": 100,
                "trading_hours_utc": {
                    "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                    "start": "00:00",
                    "end": "23:59",
                },
                "require_approval_above_usd": "400",
                "allow_short": False,
            },
            "promotion": {
                "min_paper_days": 7,
                "min_paper_trades": 20,
                "max_paper_drawdown_pct": "10",
            },
        },
        created_by="test",
    )
    db_session.add(policy)
    await db_session.commit()

    return agent
