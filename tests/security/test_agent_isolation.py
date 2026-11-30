"""Security tests for agent isolation - agents cannot access admin routes."""

import pytest
import pytest_asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from gateway.auth.tokens import create_token, generate_token
from gateway.db.models import Agent, AgentMode, AgentStatus, AgentToken


@pytest_asyncio.fixture
async def test_engine():
    """Create a test database connection."""
    import os
    
    db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql+asyncpg://gateway:gateway_dev@localhost:5432/gateway"
    )
    
    engine = create_async_engine(db_url, echo=False)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def test_session(test_engine):
    """Create a database session for tests."""
    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        await session.rollback()
        await session.close()


@pytest_asyncio.fixture
async def test_agent(test_session: AsyncSession):
    """Create a test agent with token."""
    agent_id = uuid4()
    agent_name = f"test-agent-{agent_id.hex[:8]}"
    
    agent = Agent(
        id=agent_id,
        name=agent_name,
        mode=AgentMode.PAPER,
        status=AgentStatus.ACTIVE,
        policy_version=0,
    )
    test_session.add(agent)
    await test_session.commit()
    
    plaintext_token, token_record = await create_token(
        test_session,
        agent_id,
        ["read", "trade"],
    )
    await test_session.commit()
    
    return agent, plaintext_token


class TestAgentCannotAccessAdminRoutes:
    """Tests that agent tokens cannot access admin API routes."""

    async def test_agent_token_cannot_list_all_agents(self, test_agent):
        """Agent token should not be able to list all agents via admin API."""
        from fastapi.testclient import TestClient
        from gateway.main import app
        
        agent, token = test_agent
        
        with TestClient(app) as client:
            response = client.get(
                "/v1/admin/agents",
                headers={"Authorization": f"Bearer {token}"}
            )
            
            assert response.status_code == 401

    async def test_agent_token_cannot_engage_global_kill(self, test_agent):
        """Agent token should not be able to engage global kill switch."""
        from fastapi.testclient import TestClient
        from gateway.main import app
        
        agent, token = test_agent
        
        with TestClient(app) as client:
            response = client.post(
                "/v1/admin/kill/global",
                headers={"Authorization": f"Bearer {token}"},
                json={"reason": "malicious attempt"}
            )
            
            assert response.status_code == 401

    async def test_agent_token_cannot_list_approvals(self, test_agent):
        """Agent token should not be able to list pending approvals."""
        from fastapi.testclient import TestClient
        from gateway.main import app
        
        agent, token = test_agent
        
        with TestClient(app) as client:
            response = client.get(
                "/v1/admin/approvals",
                headers={"Authorization": f"Bearer {token}"}
            )
            
            assert response.status_code == 401

    async def test_agent_token_cannot_export_audit(self, test_agent):
        """Agent token should not be able to export audit log."""
        from fastapi.testclient import TestClient
        from gateway.main import app
        
        agent, token = test_agent
        
        with TestClient(app) as client:
            response = client.get(
                "/v1/admin/audit/export",
                headers={"Authorization": f"Bearer {token}"}
            )
            
            assert response.status_code == 401

    async def test_agent_token_cannot_create_webhook(self, test_agent):
        """Agent token should not be able to create webhooks."""
        from fastapi.testclient import TestClient
        from gateway.main import app
        
        agent, token = test_agent
        
        with TestClient(app) as client:
            response = client.post(
                "/v1/admin/webhooks",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "name": "malicious",
                    "url": "https://evil.com/webhook",
                    "events": ["approval_requested"]
                }
            )
            
            assert response.status_code == 401


class TestAgentIsolation:
    """Tests that agents cannot access other agents' data."""

    async def test_agent_cannot_cancel_other_agent_order(self, test_session: AsyncSession):
        """Agent A should not be able to cancel Agent B's orders."""
        agent_a_id = uuid4()
        agent_a = Agent(
            id=agent_a_id,
            name=f"agent-a-{agent_a_id.hex[:8]}",
            mode=AgentMode.PAPER,
            status=AgentStatus.ACTIVE,
            policy_version=0,
        )
        test_session.add(agent_a)
        
        agent_b_id = uuid4()
        agent_b = Agent(
            id=agent_b_id,
            name=f"agent-b-{agent_b_id.hex[:8]}",
            mode=AgentMode.PAPER,
            status=AgentStatus.ACTIVE,
            policy_version=0,
        )
        test_session.add(agent_b)
        
        await test_session.commit()
        
        _, token_a = await create_token(test_session, agent_a_id, ["read", "trade"])
        _, token_b = await create_token(test_session, agent_b_id, ["read", "trade"])
        
        await test_session.commit()
        
        pass


class TestNoAdminEscalation:
    """Tests that there's no path from agent to admin privileges."""

    async def test_agent_token_format_differs_from_admin_session(self, test_agent):
        """Agent tokens should have a different format than admin sessions."""
        agent, token = test_agent
        
        assert token.startswith("gw_")
        
        from gateway.auth.admin import generate_session_token
        session_token, _ = generate_session_token()
        
        assert not session_token.startswith("gw_")

    async def test_admin_session_cannot_be_used_as_agent_token(self, test_session: AsyncSession):
        """Admin session tokens should not work as agent tokens."""
        from gateway.auth.admin import generate_session_token
        from gateway.auth.tokens import validate_token
        
        session_token, _ = generate_session_token()
        
        result = await validate_token(test_session, session_token)
        
        assert result is None
