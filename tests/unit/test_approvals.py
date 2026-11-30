"""Tests for approvals service."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from gateway.db.models import ApprovalStatus
from gateway.services.approvals import ApprovalError, ApprovalService


class TestApprovalServiceUnit:
    """Unit tests for ApprovalService with mocks."""

    @pytest.mark.asyncio
    async def test_get_pending_approvals_empty(self):
        """Test getting pending approvals when none exist."""
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.all.return_value = []
        mock_session.execute.return_value = mock_result

        service = ApprovalService(mock_session)
        approvals = await service.get_pending_approvals()

        assert approvals == []

    @pytest.mark.asyncio
    async def test_approve_not_found(self):
        """Test approving nonexistent approval."""
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        service = ApprovalService(mock_session)

        with pytest.raises(ApprovalError, match="not found"):
            await service.approve(uuid4(), "admin")

    @pytest.mark.asyncio
    async def test_deny_not_found(self):
        """Test denying nonexistent approval."""
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        service = ApprovalService(mock_session)

        with pytest.raises(ApprovalError, match="not found"):
            await service.deny(uuid4(), "admin")

    @pytest.mark.asyncio
    async def test_approve_already_decided(self):
        """Test approving already decided approval."""
        mock_session = AsyncMock()

        mock_approval = MagicMock()
        mock_approval.status = ApprovalStatus.APPROVED
        mock_approval.order_id = uuid4()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_approval
        mock_session.execute.return_value = mock_result

        service = ApprovalService(mock_session)

        with pytest.raises(ApprovalError, match="already approved"):
            await service.approve(uuid4(), "admin")

    @pytest.mark.asyncio
    async def test_approve_expired(self):
        """Test approving expired approval."""
        mock_session = AsyncMock()
        mock_session.flush = AsyncMock()

        mock_approval = MagicMock()
        mock_approval.id = uuid4()
        mock_approval.order_id = uuid4()
        mock_approval.status = ApprovalStatus.PENDING
        mock_approval.expires_at = datetime.now(UTC) - timedelta(minutes=5)

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_approval
        mock_session.execute.return_value = mock_result

        service = ApprovalService(mock_session)

        with patch("gateway.services.approvals.write_audit_entry", new_callable=AsyncMock):
            with pytest.raises(ApprovalError, match="expired"):
                await service.approve(uuid4(), "admin")

    @pytest.mark.asyncio
    async def test_expire_pending_no_expired(self):
        """Test expire_pending when no approvals have expired."""
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_session.execute.return_value = mock_result

        service = ApprovalService(mock_session)
        expired = await service.expire_pending()

        assert expired == 0


class TestApprovalWorkflow:
    """Tests for approval workflow."""

    def test_approval_status_values(self):
        """Test that approval status enum has expected values."""
        assert ApprovalStatus.PENDING.value == "pending"
        assert ApprovalStatus.APPROVED.value == "approved"
        assert ApprovalStatus.DENIED.value == "denied"
        assert ApprovalStatus.EXPIRED.value == "expired"

    def test_approval_error_inheritance(self):
        """Test that ApprovalError is an Exception."""
        assert issubclass(ApprovalError, Exception)

    def test_approval_error_message(self):
        """Test that ApprovalError carries message."""
        error = ApprovalError("test_code", "Test error")
        assert str(error) == "Test error"
        assert error.code == "test_code"
