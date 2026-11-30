"""Order status gate when the database returns plain strings."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from gateway.auth.tokens import TokenInfo
from gateway.db.models import AgentStatus, OrderType, enum_value
from gateway.services.orders import OrderRequest, OrderService, UnauthorizedError


def test_enum_value_reads_member_and_plain_string():
    """Persisted enums arrive as members or as the raw column string."""
    assert enum_value(AgentStatus.ACTIVE) == "active"
    assert enum_value("active") == "active"
    assert enum_value(AgentStatus.KILLED) == "killed"
    assert enum_value("killed") == "killed"
    assert enum_value(OrderType.LIMIT) == "limit"


def _service() -> OrderService:
    return OrderService(MagicMock(), MagicMock(), MagicMock(), None)


def _token() -> TokenInfo:
    return TokenInfo(
        token_id=uuid4(),
        agent_id=uuid4(),
        agent_name="example-agent",
        agent_mode="paper",
        agent_status="active",
        scopes=["read", "trade"],
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )


def _request() -> OrderRequest:
    return OrderRequest(
        symbol="BTC/USD",
        side="buy",
        type="market",
        amount=Decimal("0.001"),
        price=None,
        reason="status gate",
    )


@pytest.mark.asyncio
async def test_plain_string_active_status_passes_the_gate():
    """A string status from Postgres must not crash before the pipeline."""
    service = _service()
    service._get_agent = AsyncMock(return_value=SimpleNamespace(id=uuid4(), status="active"))
    service._check_idempotency = AsyncMock(side_effect=RuntimeError("past-gate"))

    with pytest.raises(RuntimeError, match="past-gate"):
        await service.submit_order(_token(), _request())


@pytest.mark.asyncio
async def test_plain_string_killed_status_is_denied():
    """A killed agent stored as a string is unauthorized."""
    service = _service()
    service._get_agent = AsyncMock(return_value=SimpleNamespace(id=uuid4(), status="killed"))
    service._audit_auth_failed = AsyncMock()

    with pytest.raises(UnauthorizedError, match="killed"):
        await service.submit_order(_token(), _request())


@pytest.mark.asyncio
async def test_enum_active_status_passes_the_gate():
    """An enum member status still passes the same gate."""
    service = _service()
    service._get_agent = AsyncMock(
        return_value=SimpleNamespace(id=uuid4(), status=AgentStatus.ACTIVE)
    )
    service._check_idempotency = AsyncMock(side_effect=RuntimeError("past-gate"))

    with pytest.raises(RuntimeError, match="past-gate"):
        await service.submit_order(_token(), _request())
