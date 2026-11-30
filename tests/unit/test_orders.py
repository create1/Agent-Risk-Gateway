"""Unit tests for OrderService."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import pytest_asyncio

from gateway.auth.tokens import TokenInfo
from gateway.db.models import (
    Agent,
    AgentMode,
    AgentStatus,
    ExchangeAccount,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)
from gateway.services.orders import (
    ExchangeOrderError,
    ForbiddenScopeError,
    InvalidOrderError,
    KillSwitchEngagedError,
    OrderError,
    OrderRequest,
    OrderResponse,
    OrderService,
    PendingApprovalError,
    PolicyDeniedError,
    PolicyUnavailableOrderError,
    PriceUnavailableOrderError,
    RateLimitedError,
    UnauthorizedError,
)
from gateway.services.policy_client import PolicyDecision, PolicyUnavailableError
from gateway.services.pricing import PriceUnavailableError


class TestOrderErrors:
    """Tests for OrderError hierarchy."""

    def test_order_error_creation(self):
        """Test creating base OrderError."""
        error = OrderError("TEST_CODE", "Test message", {"key": "value"})

        assert error.code == "TEST_CODE"
        assert error.message == "Test message"
        assert error.details == {"key": "value"}
        assert str(error) == "Test message"

    def test_order_error_no_details(self):
        """Test OrderError with no details."""
        error = OrderError("TEST", "Test")

        assert error.details == {}

    def test_unauthorized_error(self):
        """Test UnauthorizedError."""
        error = UnauthorizedError()
        assert error.code == "UNAUTHORIZED"
        assert "Unauthorized" in error.message

        error_custom = UnauthorizedError("Custom message")
        assert error_custom.message == "Custom message"

    def test_forbidden_scope_error(self):
        """Test ForbiddenScopeError."""
        error = ForbiddenScopeError("orders:write")

        assert error.code == "FORBIDDEN_SCOPE"
        assert "orders:write" in error.message

    def test_invalid_order_error(self):
        """Test InvalidOrderError."""
        error = InvalidOrderError("Invalid symbol", {"symbol": "INVALID"})

        assert error.code == "INVALID_ORDER"
        assert error.message == "Invalid symbol"
        assert error.details == {"symbol": "INVALID"}

    def test_policy_denied_error(self):
        """Test PolicyDeniedError."""
        violations = [{"rule": "max_notional", "message": "Too large"}]
        error = PolicyDeniedError(violations)

        assert error.code == "POLICY_DENIED"
        assert error.details["violations"] == violations

    def test_pending_approval_error(self):
        """Test PendingApprovalError."""
        approval_id = uuid4()
        expires_at = datetime.now(UTC) + timedelta(hours=1)
        error = PendingApprovalError(approval_id, expires_at)

        assert error.code == "PENDING_APPROVAL"
        assert error.details["approval_id"] == str(approval_id)
        assert error.details["expires_at"] == expires_at.isoformat()

    def test_kill_switch_engaged_error(self):
        """Test KillSwitchEngagedError."""
        error = KillSwitchEngagedError()
        assert error.code == "KILL_SWITCH_ENGAGED"

        error_reason = KillSwitchEngagedError("Emergency shutdown")
        assert "Emergency shutdown" in error_reason.message

    def test_rate_limited_error(self):
        """Test RateLimitedError."""
        error = RateLimitedError()
        assert error.code == "RATE_LIMITED"

        error_custom = RateLimitedError("Too many requests")
        assert error_custom.message == "Too many requests"

    def test_price_unavailable_order_error(self):
        """Test PriceUnavailableOrderError."""
        error = PriceUnavailableOrderError("No liquidity")

        assert error.code == "PRICE_UNAVAILABLE"
        assert error.message == "No liquidity"

    def test_policy_unavailable_order_error(self):
        """Test PolicyUnavailableOrderError."""
        error = PolicyUnavailableOrderError()
        assert error.code == "POLICY_UNAVAILABLE"

        error_custom = PolicyUnavailableOrderError("OPA down")
        assert error_custom.message == "OPA down"

    @patch("gateway.services.orders.redact", return_value="REDACTED")
    def test_exchange_order_error_redacts(self, mock_redact):
        """Test ExchangeOrderError redacts message."""
        error = ExchangeOrderError("API key: secret123")

        assert error.code == "EXCHANGE_ERROR"
        mock_redact.assert_called_once_with("API key: secret123")


class TestOrderRequest:
    """Tests for OrderRequest dataclass."""

    def test_order_request_creation(self):
        """Test creating an OrderRequest."""
        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1.5"),
            price=None,
            reason="Test order",
        )

        assert request.symbol == "BTC/USD"
        assert request.side == "buy"
        assert request.type == "market"
        assert request.amount == Decimal("1.5")
        assert request.price is None
        assert request.reason == "Test order"
        assert request.client_order_id is None

    def test_order_request_with_client_id(self):
        """Test OrderRequest with client order ID."""
        request = OrderRequest(
            symbol="ETH/USD",
            side="sell",
            type="limit",
            amount=Decimal("10"),
            price=Decimal("3000"),
            reason="Limit sell",
            client_order_id="my-order-123",
        )

        assert request.client_order_id == "my-order-123"


class TestOrderResponse:
    """Tests for OrderResponse dataclass."""

    def test_order_response_creation(self):
        """Test creating an OrderResponse."""
        order_id = uuid4()
        now = datetime.now(UTC)

        response = OrderResponse(
            order_id=order_id,
            client_order_id="client-123",
            status="open",
            symbol="BTC/USD",
            side="buy",
            type="limit",
            amount=Decimal("1"),
            price=Decimal("50000"),
            notional_usd=Decimal("50000"),
            filled_amount=Decimal("0"),
            avg_fill_price=None,
            created_at=now,
        )

        assert response.order_id == order_id
        assert response.client_order_id == "client-123"
        assert response.status == "open"
        assert response.approval_id is None


class TestOrderService:
    """Tests for OrderService."""

    @pytest_asyncio.fixture
    def mock_session(self):
        """Create a mock database session."""
        session = AsyncMock()
        session.execute = AsyncMock()
        session.flush = AsyncMock()
        session.add = MagicMock()
        session.commit = AsyncMock()
        return session

    @pytest_asyncio.fixture
    def mock_adapter(self):
        """Create a mock exchange adapter."""
        adapter = AsyncMock()
        return adapter

    @pytest_asyncio.fixture
    def mock_opa(self):
        """Create a mock OPA client."""
        opa = AsyncMock()
        return opa

    @pytest_asyncio.fixture
    def mock_redis(self):
        """Create a mock Redis client."""
        redis_client = AsyncMock()
        redis_client.hgetall = AsyncMock(return_value={})
        redis_client.zremrangebyscore = AsyncMock()
        redis_client.zcard = AsyncMock(return_value=0)
        redis_client.zadd = AsyncMock()
        redis_client.expire = AsyncMock()
        return redis_client

    @pytest.fixture(autouse=True)
    def mock_settings(self):
        """Create mock settings."""
        settings = MagicMock()
        settings.approval_expiry_minutes = 60
        settings.usd_equivalents = ["USD", "USDT", "USDC"]
        with (
            patch("gateway.services.orders.get_settings", return_value=settings),
            patch("gateway.services.pricing.get_settings", return_value=settings),
        ):
            yield settings

    @pytest_asyncio.fixture
    def service(self, mock_session, mock_adapter, mock_opa, mock_redis):
        """Create an OrderService with mocks."""
        svc = OrderService(mock_session, mock_adapter, mock_opa, mock_redis)
        return svc

    @pytest_asyncio.fixture
    def mock_token(self):
        """Create a mock token."""
        return TokenInfo(
            token_id=uuid4(),
            agent_id=uuid4(),
            agent_name="test-agent",
            agent_mode="paper",
            agent_status="active",
            scopes=["trade"],
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

    @pytest_asyncio.fixture
    def mock_agent(self):
        """Create a mock agent."""
        agent = MagicMock(spec=Agent)
        agent.id = uuid4()
        agent.name = "test-agent"
        agent.mode = AgentMode.PAPER
        agent.status = AgentStatus.ACTIVE
        agent.policy_version = 1
        return agent

    @pytest_asyncio.fixture
    def mock_policy(self):
        """Create a mock policy."""
        policy = MagicMock()
        policy.exchange_account = "test-account"
        policy.to_opa_policy = MagicMock(return_value={"rules": {}})
        return policy

    @pytest_asyncio.fixture
    def mock_exchange_account(self):
        """Create a mock exchange account."""
        account = MagicMock(spec=ExchangeAccount)
        account.id = uuid4()
        account.name = "test-account"
        return account

    # Tests for _validate_request

    def test_validate_request_valid(self, service):
        """Test _validate_request accepts valid request."""
        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Valid reason",
        )

        # Should not raise
        service._validate_request(request)

    def test_validate_request_invalid_side(self, service):
        """Test _validate_request rejects invalid side."""
        request = OrderRequest(
            symbol="BTC/USD",
            side="invalid",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test",
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            service._validate_request(request)

        assert "Invalid side" in str(exc_info.value)

    def test_validate_request_invalid_type(self, service):
        """Test _validate_request rejects invalid type."""
        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="invalid",
            amount=Decimal("1"),
            price=None,
            reason="Test",
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            service._validate_request(request)

        assert "Invalid type" in str(exc_info.value)

    def test_validate_request_negative_amount(self, service):
        """Test _validate_request rejects negative amount."""
        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("-1"),
            price=None,
            reason="Test",
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            service._validate_request(request)

        assert "positive" in str(exc_info.value).lower()

    def test_validate_request_zero_amount(self, service):
        """Test _validate_request rejects zero amount."""
        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("0"),
            price=None,
            reason="Test",
        )

        with pytest.raises(InvalidOrderError):
            service._validate_request(request)

    def test_validate_request_limit_no_price(self, service):
        """Test _validate_request rejects limit order without price."""
        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="limit",
            amount=Decimal("1"),
            price=None,
            reason="Test",
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            service._validate_request(request)

        assert "require a price" in str(exc_info.value)

    def test_validate_request_negative_price(self, service):
        """Test _validate_request rejects negative price."""
        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="limit",
            amount=Decimal("1"),
            price=Decimal("-100"),
            reason="Test",
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            service._validate_request(request)

        assert "positive" in str(exc_info.value).lower()

    def test_validate_request_no_reason(self, service):
        """Test _validate_request rejects empty reason."""
        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="",
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            service._validate_request(request)

        assert "Reason is required" in str(exc_info.value)

    def test_validate_request_reason_too_long(self, service):
        """Test _validate_request rejects reason over 500 chars."""
        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="x" * 501,
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            service._validate_request(request)

        assert "too long" in str(exc_info.value)

    # Tests for _map_order_status

    def test_map_order_status_known(self, service):
        """Test _map_order_status maps known statuses."""
        assert service._map_order_status("open") == OrderStatus.OPEN
        assert service._map_order_status("closed") == OrderStatus.FILLED
        assert service._map_order_status("canceled") == OrderStatus.CANCELED
        assert service._map_order_status("expired") == OrderStatus.EXPIRED
        assert service._map_order_status("partially_filled") == OrderStatus.PARTIALLY_FILLED

    def test_map_order_status_unknown(self, service):
        """Test _map_order_status defaults to SUBMITTED for unknown."""
        assert service._map_order_status("unknown") == OrderStatus.SUBMITTED
        assert service._map_order_status("pending") == OrderStatus.SUBMITTED

    # Tests for _order_to_response

    def test_order_to_response(self, service):
        """Test _order_to_response converts Order to OrderResponse."""
        order = MagicMock(spec=Order)
        order.id = uuid4()
        order.client_order_id = "client-123"
        order.status = OrderStatus.OPEN
        order.symbol = "BTC/USD"
        order.side = OrderSide.BUY
        order.type = OrderType.LIMIT
        order.amount = Decimal("1")
        order.price = Decimal("50000")
        order.notional_usd_est = Decimal("50000")
        order.filled_amount = Decimal("0.5")
        order.avg_fill_price = Decimal("49900")
        order.created_at = datetime.now(UTC)
        order.approval_id = None

        response = service._order_to_response(order)

        assert response.order_id == order.id
        assert response.client_order_id == "client-123"
        assert response.status == "open"
        assert response.symbol == "BTC/USD"
        assert response.side == "buy"
        assert response.type == "limit"

    # Tests for _check_kill_switch

    async def test_check_kill_switch_not_engaged(self, service):
        """Test _check_kill_switch passes when not engaged."""
        agent_id = uuid4()
        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))

        # Should not raise
        await service._check_kill_switch(agent_id)

    async def test_check_kill_switch_engaged(self, service):
        """Test _check_kill_switch raises when engaged."""
        agent_id = uuid4()
        service._killswitch.is_engaged = AsyncMock(return_value=(True, "Emergency"))

        with pytest.raises(KillSwitchEngagedError) as exc_info:
            await service._check_kill_switch(agent_id)

        assert "Emergency" in str(exc_info.value)

    # Tests for _check_idempotency

    async def test_check_idempotency_no_client_id(self, service, mock_session):
        """Test _check_idempotency returns None when no client_order_id."""
        result = await service._check_idempotency(uuid4(), None)

        assert result is None
        mock_session.execute.assert_not_called()

    async def test_check_idempotency_not_found(self, service, mock_session):
        """Test _check_idempotency returns None when no existing order."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        result = await service._check_idempotency(uuid4(), "client-123")

        assert result is None

    async def test_check_idempotency_found(self, service, mock_session):
        """Test _check_idempotency returns existing order."""
        existing_order = MagicMock(spec=Order)
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_order
        mock_session.execute.return_value = mock_result

        result = await service._check_idempotency(uuid4(), "client-123")

        assert result is existing_order

    # Tests for _get_agent

    async def test_get_agent_found(self, service, mock_session, mock_agent):
        """Test _get_agent returns agent when found."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute.return_value = mock_result

        result = await service._get_agent(mock_agent.id)

        assert result is mock_agent

    async def test_get_agent_not_found(self, service, mock_session):
        """Test _get_agent returns None when not found."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        result = await service._get_agent(uuid4())

        assert result is None

    # Integration-like tests for submit_order path

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_agent_not_found(
        self, mock_audit, service, mock_session, mock_token
    ):
        """Test submit_order raises when agent not found."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test",
        )

        with pytest.raises(UnauthorizedError) as exc_info:
            await service.submit_order(mock_token, request)

        assert "not found" in str(exc_info.value).lower()

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_agent_inactive(
        self, mock_audit, service, mock_session, mock_token, mock_agent
    ):
        """Test submit_order raises when agent is inactive."""
        mock_agent.status = MagicMock()
        mock_agent.status.value = "inactive"

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute.return_value = mock_result

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test",
        )

        with pytest.raises(UnauthorizedError) as exc_info:
            await service.submit_order(mock_token, request)

        assert "inactive" in str(exc_info.value).lower()

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_validation_fails(
        self, mock_audit, service, mock_session, mock_token, mock_agent
    ):
        """Test submit_order raises on invalid request."""
        mock_agent.status = AgentStatus.ACTIVE

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute.return_value = mock_result

        request = OrderRequest(
            symbol="BTC/USD",
            side="invalid",  # Invalid side
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test",
        )

        with pytest.raises(InvalidOrderError):
            await service.submit_order(mock_token, request)

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_kill_switch_engaged(
        self, mock_audit, service, mock_session, mock_token, mock_agent
    ):
        """Test submit_order raises when kill switch is engaged."""
        mock_agent.status = AgentStatus.ACTIVE

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute.return_value = mock_result

        service._killswitch.is_engaged = AsyncMock(return_value=(True, "Emergency"))

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test",
        )

        with pytest.raises(KillSwitchEngagedError):
            await service.submit_order(mock_token, request)

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_unknown_symbol(
        self, mock_audit, service, mock_session, mock_adapter, mock_token, mock_agent
    ):
        """Test submit_order raises on unknown symbol."""
        mock_agent.status = AgentStatus.ACTIVE

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute.return_value = mock_result

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))
        mock_adapter.get_market.return_value = None

        request = OrderRequest(
            symbol="UNKNOWN/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test",
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            await service.submit_order(mock_token, request)

        assert "Unknown symbol" in str(exc_info.value)

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_amount_below_min(
        self, mock_audit, service, mock_session, mock_adapter, mock_token, mock_agent
    ):
        """Test submit_order raises when amount below minimum."""
        mock_agent.status = AgentStatus.ACTIVE

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute.return_value = mock_result

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))

        mock_market = MagicMock()
        mock_market.min_amount = Decimal("0.001")
        mock_market.max_amount = None
        mock_adapter.get_market.return_value = mock_market

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("0.0001"),  # Below min
            price=None,
            reason="Test",
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            await service.submit_order(mock_token, request)

        assert "below minimum" in str(exc_info.value)

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_amount_above_max(
        self, mock_audit, service, mock_session, mock_adapter, mock_token, mock_agent
    ):
        """Test submit_order raises when amount above maximum."""
        mock_agent.status = AgentStatus.ACTIVE

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute.return_value = mock_result

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))

        mock_market = MagicMock()
        mock_market.min_amount = None
        mock_market.max_amount = Decimal("100")
        mock_adapter.get_market.return_value = mock_market

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1000"),  # Above max
            price=None,
            reason="Test",
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            await service.submit_order(mock_token, request)

        assert "above maximum" in str(exc_info.value)

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_price_unavailable(
        self, mock_audit, service, mock_session, mock_adapter, mock_token, mock_agent
    ):
        """Test submit_order raises when price unavailable."""
        mock_agent.status = AgentStatus.ACTIVE

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute.return_value = mock_result

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))

        mock_market = MagicMock()
        mock_market.min_amount = None
        mock_market.max_amount = None
        mock_adapter.get_market.return_value = mock_market

        service._pricing.get_order_notional_usd = AsyncMock(
            side_effect=PriceUnavailableError("No liquidity")
        )

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test",
        )

        with pytest.raises(PriceUnavailableOrderError):
            await service.submit_order(mock_token, request)

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_no_policy(
        self, mock_audit, service, mock_session, mock_adapter, mock_token, mock_agent
    ):
        """Test submit_order raises when no policy configured."""
        mock_agent.status = AgentStatus.ACTIVE

        # First call returns agent, second returns None for policy
        def execute_side_effect(_):
            result = MagicMock()
            result.scalar_one_or_none.return_value = mock_agent
            return result

        mock_session.execute.side_effect = [
            # Agent lookup
            MagicMock(**{"scalar_one_or_none.return_value": mock_agent}),
            # Idempotency check
            MagicMock(**{"scalar_one_or_none.return_value": None}),
            # Policy lookup - no policy
            MagicMock(**{"scalar_one_or_none.return_value": None}),
        ]

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))

        mock_market = MagicMock()
        mock_market.min_amount = None
        mock_market.max_amount = None
        mock_adapter.get_market.return_value = mock_market

        service._pricing.get_order_notional_usd = AsyncMock(
            return_value=(Decimal("50000"), Decimal("50000"))
        )
        service._pricing.get_mid_price = AsyncMock(return_value=Decimal("50000"))

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test order",
        )

        with pytest.raises(PolicyUnavailableOrderError) as exc_info:
            await service.submit_order(mock_token, request)

        assert "No policy configured" in str(exc_info.value)

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_policy_error(
        self,
        mock_audit,
        service,
        mock_session,
        mock_adapter,
        mock_opa,
        mock_token,
        mock_agent,
        mock_policy,
        mock_exchange_account,
    ):
        """Test submit_order raises on OPA error."""
        mock_agent.status = AgentStatus.ACTIVE

        mock_session.execute.side_effect = [
            MagicMock(**{"scalar_one_or_none.return_value": mock_agent}),
            MagicMock(**{"scalar_one_or_none.return_value": None}),  # idempotency
        ]

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))

        mock_market = MagicMock()
        mock_market.min_amount = None
        mock_market.max_amount = None
        mock_adapter.get_market.return_value = mock_market

        service._pricing.get_order_notional_usd = AsyncMock(
            return_value=(Decimal("50000"), Decimal("50000"))
        )
        service._pricing.get_mid_price = AsyncMock(return_value=Decimal("50000"))

        # Mock _get_agent_policy to return the mock policy
        service._get_agent_policy = AsyncMock(return_value=mock_policy)

        service._state.get_agent_state = AsyncMock(
            return_value={
                "daily_notional_usd": Decimal("0"),
                "daily_realized_pnl_usd": Decimal("0"),
                "open_orders": 0,
                "orders_last_minute": 0,
                "position_notional_usd": Decimal("0"),
                "allocation_used_usd": Decimal("0"),
                "position_qty": Decimal("0"),
            }
        )

        mock_opa.evaluate_order.side_effect = PolicyUnavailableError("OPA down")

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test order",
        )

        with pytest.raises(PolicyUnavailableOrderError):
            await service.submit_order(mock_token, request)

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_policy_denied(
        self,
        mock_audit,
        service,
        mock_session,
        mock_adapter,
        mock_opa,
        mock_token,
        mock_agent,
        mock_policy,
        mock_exchange_account,
    ):
        """Test submit_order raises when policy denies order."""
        mock_agent.status = AgentStatus.ACTIVE
        mock_agent.policy_version = 1

        mock_session.execute.side_effect = [
            MagicMock(**{"scalar_one_or_none.return_value": mock_agent}),
            MagicMock(**{"scalar_one_or_none.return_value": None}),  # idempotency
        ]

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))

        mock_market = MagicMock()
        mock_market.min_amount = None
        mock_market.max_amount = None
        mock_adapter.get_market.return_value = mock_market

        service._pricing.get_order_notional_usd = AsyncMock(
            return_value=(Decimal("50000"), Decimal("50000"))
        )
        service._pricing.get_mid_price = AsyncMock(return_value=Decimal("50000"))
        service._get_agent_policy = AsyncMock(return_value=mock_policy)
        service._get_exchange_account = AsyncMock(return_value=mock_exchange_account)
        service._state.get_agent_state = AsyncMock(
            return_value={
                "daily_notional_usd": Decimal("0"),
                "daily_realized_pnl_usd": Decimal("0"),
                "open_orders": 0,
                "orders_last_minute": 0,
                "position_notional_usd": Decimal("0"),
                "allocation_used_usd": Decimal("0"),
                "position_qty": Decimal("0"),
            }
        )

        violations = [{"rule": "max_notional", "message": "Order too large"}]
        mock_opa.evaluate_order.return_value = PolicyDecision(
            result="deny",
            violations=violations,
            input_hash="abc123",
            latency_ms=50,
        )

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test order",
        )

        with pytest.raises(PolicyDeniedError) as exc_info:
            await service.submit_order(mock_token, request)

        assert exc_info.value.details["violations"] == violations

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_requires_approval(
        self,
        mock_audit,
        service,
        mock_session,
        mock_adapter,
        mock_opa,
        mock_token,
        mock_agent,
        mock_policy,
        mock_exchange_account,
    ):
        """Test submit_order raises when approval required."""
        mock_agent.status = AgentStatus.ACTIVE
        mock_agent.policy_version = 1

        mock_session.execute.side_effect = [
            MagicMock(**{"scalar_one_or_none.return_value": mock_agent}),
            MagicMock(**{"scalar_one_or_none.return_value": None}),  # idempotency
        ]

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))

        mock_market = MagicMock()
        mock_market.min_amount = None
        mock_market.max_amount = None
        mock_adapter.get_market.return_value = mock_market

        service._pricing.get_order_notional_usd = AsyncMock(
            return_value=(Decimal("50000"), Decimal("50000"))
        )
        service._pricing.get_mid_price = AsyncMock(return_value=Decimal("50000"))
        service._get_agent_policy = AsyncMock(return_value=mock_policy)
        service._get_exchange_account = AsyncMock(return_value=mock_exchange_account)
        service._state.get_agent_state = AsyncMock(
            return_value={
                "daily_notional_usd": Decimal("0"),
                "daily_realized_pnl_usd": Decimal("0"),
                "open_orders": 0,
                "orders_last_minute": 0,
                "position_notional_usd": Decimal("0"),
                "allocation_used_usd": Decimal("0"),
                "position_qty": Decimal("0"),
            }
        )

        mock_opa.evaluate_order.return_value = PolicyDecision(
            result="require_approval",
            violations=[{"rule": "approval_threshold", "message": "Above limit"}],
            input_hash="abc123",
            latency_ms=50,
        )

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test order",
        )

        with pytest.raises(PendingApprovalError) as exc_info:
            await service.submit_order(mock_token, request)

        assert "approval_id" in exc_info.value.details

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_no_exchange_account(
        self,
        mock_audit,
        service,
        mock_session,
        mock_adapter,
        mock_opa,
        mock_token,
        mock_agent,
        mock_policy,
    ):
        """Test submit_order raises when no exchange account."""
        mock_agent.status = AgentStatus.ACTIVE
        mock_agent.policy_version = 1

        mock_session.execute.side_effect = [
            MagicMock(**{"scalar_one_or_none.return_value": mock_agent}),
            MagicMock(**{"scalar_one_or_none.return_value": None}),  # idempotency
        ]

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))

        mock_market = MagicMock()
        mock_market.min_amount = None
        mock_market.max_amount = None
        mock_adapter.get_market.return_value = mock_market

        service._pricing.get_order_notional_usd = AsyncMock(
            return_value=(Decimal("50000"), Decimal("50000"))
        )
        service._pricing.get_mid_price = AsyncMock(return_value=Decimal("50000"))
        service._get_agent_policy = AsyncMock(return_value=mock_policy)
        service._get_exchange_account = AsyncMock(return_value=None)  # No exchange account
        service._state.get_agent_state = AsyncMock(
            return_value={
                "daily_notional_usd": Decimal("0"),
                "daily_realized_pnl_usd": Decimal("0"),
                "open_orders": 0,
                "orders_last_minute": 0,
                "position_notional_usd": Decimal("0"),
                "allocation_used_usd": Decimal("0"),
                "position_qty": Decimal("0"),
            }
        )

        mock_opa.evaluate_order.return_value = PolicyDecision(
            result="allow",
            violations=[],
            input_hash="abc123",
            latency_ms=50,
        )

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test order",
        )

        with pytest.raises(InvalidOrderError) as exc_info:
            await service.submit_order(mock_token, request)

        assert "exchange account" in str(exc_info.value).lower()

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_killswitch_authoritative(
        self,
        mock_audit,
        service,
        mock_session,
        mock_adapter,
        mock_opa,
        mock_token,
        mock_agent,
        mock_policy,
        mock_exchange_account,
    ):
        """Test submit_order checks authoritative kill switch before sending."""
        mock_agent.status = AgentStatus.ACTIVE
        mock_agent.policy_version = 1

        mock_session.execute.side_effect = [
            MagicMock(**{"scalar_one_or_none.return_value": mock_agent}),
            MagicMock(**{"scalar_one_or_none.return_value": None}),  # idempotency
        ]

        # Initial check passes
        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))
        # Authoritative check fails
        service._killswitch.check_postgres_authoritative = AsyncMock(
            return_value=(True, "Emergency")
        )

        mock_market = MagicMock()
        mock_market.min_amount = None
        mock_market.max_amount = None
        mock_adapter.get_market.return_value = mock_market

        service._pricing.get_order_notional_usd = AsyncMock(
            return_value=(Decimal("50000"), Decimal("50000"))
        )
        service._pricing.get_mid_price = AsyncMock(return_value=Decimal("50000"))
        service._get_agent_policy = AsyncMock(return_value=mock_policy)
        service._get_exchange_account = AsyncMock(return_value=mock_exchange_account)
        service._state.get_agent_state = AsyncMock(
            return_value={
                "daily_notional_usd": Decimal("0"),
                "daily_realized_pnl_usd": Decimal("0"),
                "open_orders": 0,
                "orders_last_minute": 0,
                "position_notional_usd": Decimal("0"),
                "allocation_used_usd": Decimal("0"),
                "position_qty": Decimal("0"),
            }
        )

        mock_opa.evaluate_order.return_value = PolicyDecision(
            result="allow",
            violations=[],
            input_hash="abc123",
            latency_ms=50,
        )

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test order",
        )

        with pytest.raises(KillSwitchEngagedError):
            await service.submit_order(mock_token, request)

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_exchange_error(
        self,
        mock_audit,
        service,
        mock_session,
        mock_adapter,
        mock_opa,
        mock_token,
        mock_agent,
        mock_policy,
        mock_exchange_account,
    ):
        """Test submit_order handles exchange errors."""
        from gateway.exchanges.adapter import ExchangeError

        mock_agent.status = AgentStatus.ACTIVE
        mock_agent.policy_version = 1

        mock_session.execute.side_effect = [
            MagicMock(**{"scalar_one_or_none.return_value": mock_agent}),
            MagicMock(**{"scalar_one_or_none.return_value": None}),  # idempotency
        ]

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))
        service._killswitch.check_postgres_authoritative = AsyncMock(return_value=(False, None))

        mock_market = MagicMock()
        mock_market.min_amount = None
        mock_market.max_amount = None
        mock_adapter.get_market.return_value = mock_market

        service._pricing.get_order_notional_usd = AsyncMock(
            return_value=(Decimal("50000"), Decimal("50000"))
        )
        service._pricing.get_mid_price = AsyncMock(return_value=Decimal("50000"))
        service._get_agent_policy = AsyncMock(return_value=mock_policy)
        service._get_exchange_account = AsyncMock(return_value=mock_exchange_account)
        service._state.get_agent_state = AsyncMock(
            return_value={
                "daily_notional_usd": Decimal("0"),
                "daily_realized_pnl_usd": Decimal("0"),
                "open_orders": 0,
                "orders_last_minute": 0,
                "position_notional_usd": Decimal("0"),
                "allocation_used_usd": Decimal("0"),
                "position_qty": Decimal("0"),
            }
        )

        mock_opa.evaluate_order.return_value = PolicyDecision(
            result="allow",
            violations=[],
            input_hash="abc123",
            latency_ms=50,
        )

        mock_adapter.create_order.side_effect = ExchangeError("Insufficient balance")

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test order",
        )

        with pytest.raises(ExchangeOrderError):
            await service.submit_order(mock_token, request)

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_success(
        self,
        mock_audit,
        service,
        mock_session,
        mock_adapter,
        mock_opa,
        mock_token,
        mock_agent,
        mock_policy,
        mock_exchange_account,
    ):
        """Test successful order submission."""
        from gateway.exchanges.adapter import OrderResult

        mock_agent.status = AgentStatus.ACTIVE
        mock_agent.policy_version = 1

        mock_session.execute.side_effect = [
            MagicMock(**{"scalar_one_or_none.return_value": mock_agent}),
            MagicMock(**{"scalar_one_or_none.return_value": None}),  # idempotency
        ]

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))
        service._killswitch.check_postgres_authoritative = AsyncMock(return_value=(False, None))

        mock_market = MagicMock()
        mock_market.min_amount = None
        mock_market.max_amount = None
        mock_adapter.get_market.return_value = mock_market

        service._pricing.get_order_notional_usd = AsyncMock(
            return_value=(Decimal("50000"), Decimal("50000"))
        )
        service._pricing.get_mid_price = AsyncMock(return_value=Decimal("50000"))
        service._get_agent_policy = AsyncMock(return_value=mock_policy)
        service._get_exchange_account = AsyncMock(return_value=mock_exchange_account)
        service._state.get_agent_state = AsyncMock(
            return_value={
                "daily_notional_usd": Decimal("0"),
                "daily_realized_pnl_usd": Decimal("0"),
                "open_orders": 0,
                "orders_last_minute": 0,
                "position_notional_usd": Decimal("0"),
                "allocation_used_usd": Decimal("0"),
                "position_qty": Decimal("0"),
            }
        )
        service._state.record_order_submitted = AsyncMock()

        mock_opa.evaluate_order.return_value = PolicyDecision(
            result="allow",
            violations=[],
            input_hash="abc123",
            latency_ms=50,
        )

        mock_adapter.create_order.return_value = OrderResult(
            exchange_order_id="exch-123",
            client_order_id="client-123",
            status="open",
            filled_amount=Decimal("0"),
            avg_fill_price=None,
            fee=Decimal("0"),
            fee_currency="USD",
            timestamp=datetime.now(UTC),
        )

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test order",
        )

        response = await service.submit_order(mock_token, request)

        assert response.symbol == "BTC/USD"
        assert response.side == "buy"
        assert response.status == "open"
        service._state.record_order_submitted.assert_called_once()

    @patch("gateway.services.orders.write_audit_entry", new_callable=AsyncMock)
    async def test_submit_order_idempotent(
        self, mock_audit, service, mock_session, mock_adapter, mock_token, mock_agent
    ):
        """Test submit_order returns existing order for same client_order_id."""
        mock_agent.status = AgentStatus.ACTIVE

        existing_order = MagicMock(spec=Order)
        existing_order.id = uuid4()
        existing_order.client_order_id = "my-order-123"
        existing_order.status = OrderStatus.FILLED
        existing_order.symbol = "BTC/USD"
        existing_order.side = OrderSide.BUY
        existing_order.type = OrderType.MARKET
        existing_order.amount = Decimal("1")
        existing_order.price = None
        existing_order.notional_usd_est = Decimal("50000")
        existing_order.filled_amount = Decimal("1")
        existing_order.avg_fill_price = Decimal("50000")
        existing_order.created_at = datetime.now(UTC)
        existing_order.approval_id = None

        mock_session.execute.side_effect = [
            MagicMock(**{"scalar_one_or_none.return_value": mock_agent}),
            MagicMock(**{"scalar_one_or_none.return_value": existing_order}),  # idempotency hit
        ]

        service._killswitch.is_engaged = AsyncMock(return_value=(False, None))

        request = OrderRequest(
            symbol="BTC/USD",
            side="buy",
            type="market",
            amount=Decimal("1"),
            price=None,
            reason="Test order",
            client_order_id="my-order-123",
        )

        response = await service.submit_order(mock_token, request)

        assert response.client_order_id == "my-order-123"
        assert response.status == "filled"
        # Should not have called adapter
        mock_adapter.create_order.assert_not_called()
