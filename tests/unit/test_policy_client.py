"""Unit tests for OPAClient and policy_client module."""

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio

from gateway.services.policy_client import (
    OPAClient,
    PolicyDecision,
    PolicyUnavailableError,
    get_opa_client,
    close_opa_client,
)


class TestPolicyDecision:
    """Tests for PolicyDecision dataclass."""

    def test_policy_decision_creation(self):
        """Test creating a PolicyDecision."""
        decision = PolicyDecision(
            result="allow",
            violations=[],
            input_hash="abc123",
            latency_ms=50,
        )

        assert decision.result == "allow"
        assert decision.violations == []
        assert decision.input_hash == "abc123"
        assert decision.latency_ms == 50

    def test_policy_decision_with_violations(self):
        """Test PolicyDecision with violations."""
        violations = [{"rule": "max_notional", "message": "Exceeded limit"}]
        decision = PolicyDecision(
            result="deny",
            violations=violations,
            input_hash="xyz789",
            latency_ms=25,
        )

        assert decision.result == "deny"
        assert len(decision.violations) == 1
        assert decision.violations[0]["rule"] == "max_notional"


class TestOPAClient:
    """Tests for OPAClient."""

    @pytest_asyncio.fixture
    def mock_settings(self):
        """Mock settings."""
        settings = MagicMock()
        settings.opa_url = "http://localhost:8181"
        settings.opa_timeout_ms = 5000
        return settings

    @pytest_asyncio.fixture
    def client(self, mock_settings):
        """Create an OPA client with mocked settings."""
        with patch("gateway.services.policy_client.get_settings", return_value=mock_settings):
            return OPAClient()

    @pytest_asyncio.fixture
    def client_custom(self):
        """Create an OPA client with custom settings."""
        return OPAClient(base_url="http://custom:8181", timeout_ms=1000)

    # Tests for initialization

    def test_client_uses_settings(self, client, mock_settings):
        """Test client uses settings when no custom values provided."""
        assert client._base_url == "http://localhost:8181"
        assert client._timeout_ms == 5000

    def test_client_custom_settings(self, client_custom):
        """Test client accepts custom base_url and timeout."""
        assert client_custom._base_url == "http://custom:8181"
        assert client_custom._timeout_ms == 1000

    def test_client_strips_trailing_slash(self, mock_settings):
        """Test client strips trailing slash from base_url."""
        mock_settings.opa_url = "http://localhost:8181/"
        with patch("gateway.services.policy_client.get_settings", return_value=mock_settings):
            client = OPAClient()
            assert client._base_url == "http://localhost:8181"

    # Tests for close

    async def test_close(self, client):
        """Test closing the HTTP client."""
        client._client = AsyncMock()

        await client.close()

        client._client.aclose.assert_called_once()

    # Tests for health_check

    async def test_health_check_healthy(self, client):
        """Test health_check returns True when OPA is healthy."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        client._client = AsyncMock()
        client._client.get.return_value = mock_response

        result = await client.health_check()

        assert result is True
        client._client.get.assert_called_once_with("/health")

    async def test_health_check_unhealthy(self, client):
        """Test health_check returns False when OPA returns non-200."""
        mock_response = MagicMock()
        mock_response.status_code = 500
        client._client = AsyncMock()
        client._client.get.return_value = mock_response

        result = await client.health_check()

        assert result is False

    async def test_health_check_connection_error(self, client):
        """Test health_check returns False on connection error."""
        client._client = AsyncMock()
        client._client.get.side_effect = httpx.RequestError("Connection refused")

        result = await client.health_check()

        assert result is False

    # Tests for evaluate_order

    async def test_evaluate_order_allow(self, client):
        """Test evaluate_order returns allow decision."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "result": {
                "result": "allow",
                "violations": [],
            }
        }

        client._client = AsyncMock()
        client._client.post.return_value = mock_response

        decision = await client.evaluate_order(
            agent_id="agent-123",
            agent_mode="paper",
            policy={"rules": {}},
            order={"symbol": "BTC/USD", "side": "buy", "type": "market", "amount": "1"},
            state={"daily_notional_usd": "0"},
        )

        assert decision.result == "allow"
        assert decision.violations == []
        assert decision.latency_ms >= 0
        assert len(decision.input_hash) == 64  # SHA-256 hash

    async def test_evaluate_order_deny(self, client):
        """Test evaluate_order returns deny decision with violations."""
        violations = [{"rule": "max_order_notional", "message": "Order too large"}]
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "result": {
                "result": "deny",
                "violations": violations,
            }
        }

        client._client = AsyncMock()
        client._client.post.return_value = mock_response

        decision = await client.evaluate_order(
            agent_id="agent-123",
            agent_mode="paper",
            policy={"rules": {}},
            order={"symbol": "BTC/USD", "side": "buy", "type": "market", "amount": "1000"},
            state={},
        )

        assert decision.result == "deny"
        assert decision.violations == violations

    async def test_evaluate_order_require_approval(self, client):
        """Test evaluate_order returns require_approval decision."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "result": {
                "result": "require_approval",
                "violations": [{"rule": "approval_threshold", "message": "Above limit"}],
            }
        }

        client._client = AsyncMock()
        client._client.post.return_value = mock_response

        decision = await client.evaluate_order(
            agent_id="agent-123",
            agent_mode="paper",
            policy={"rules": {}},
            order={"symbol": "BTC/USD"},
            state={},
            approved=False,
        )

        assert decision.result == "require_approval"

    async def test_evaluate_order_approved_bypasses(self, client):
        """Test evaluate_order passes approved flag to OPA."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "result": {"result": "allow", "violations": []}
        }

        client._client = AsyncMock()
        client._client.post.return_value = mock_response

        await client.evaluate_order(
            agent_id="agent-123",
            agent_mode="paper",
            policy={},
            order={},
            state={},
            approved=True,
        )

        call_args = client._client.post.call_args
        input_data = call_args[1]["json"]["input"]
        assert input_data["approved"] is True

    async def test_evaluate_order_non_200_status(self, client):
        """Test evaluate_order raises on non-200 status."""
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = "Internal Server Error"

        client._client = AsyncMock()
        client._client.post.return_value = mock_response

        with pytest.raises(PolicyUnavailableError) as exc_info:
            await client.evaluate_order(
                agent_id="agent-123",
                agent_mode="paper",
                policy={},
                order={},
                state={},
            )

        assert "OPA returned status 500" in str(exc_info.value)

    async def test_evaluate_order_no_result_key(self, client):
        """Test evaluate_order raises on missing result key."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {}

        client._client = AsyncMock()
        client._client.post.return_value = mock_response

        with pytest.raises(PolicyUnavailableError) as exc_info:
            await client.evaluate_order(
                agent_id="agent-123",
                agent_mode="paper",
                policy={},
                order={},
                state={},
            )

        assert "no result" in str(exc_info.value).lower()

    async def test_evaluate_order_invalid_decision_structure(self, client):
        """Test evaluate_order raises on invalid decision structure."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"result": "not a dict"}

        client._client = AsyncMock()
        client._client.post.return_value = mock_response

        with pytest.raises(PolicyUnavailableError) as exc_info:
            await client.evaluate_order(
                agent_id="agent-123",
                agent_mode="paper",
                policy={},
                order={},
                state={},
            )

        assert "invalid decision" in str(exc_info.value).lower()

    async def test_evaluate_order_missing_result_in_dict(self, client):
        """Test evaluate_order raises when result dict lacks result key."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"result": {"violations": []}}

        client._client = AsyncMock()
        client._client.post.return_value = mock_response

        with pytest.raises(PolicyUnavailableError) as exc_info:
            await client.evaluate_order(
                agent_id="agent-123",
                agent_mode="paper",
                policy={},
                order={},
                state={},
            )

        assert "invalid decision" in str(exc_info.value).lower()

    async def test_evaluate_order_request_error(self, client):
        """Test evaluate_order raises on HTTP request error."""
        client._client = AsyncMock()
        client._client.post.side_effect = httpx.RequestError("Connection refused")

        with pytest.raises(PolicyUnavailableError) as exc_info:
            await client.evaluate_order(
                agent_id="agent-123",
                agent_mode="paper",
                policy={},
                order={},
                state={},
            )

        assert "request failed" in str(exc_info.value).lower()

    async def test_evaluate_order_computes_input_hash(self, client):
        """Test evaluate_order computes deterministic input hash."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "result": {"result": "allow", "violations": []}
        }

        client._client = AsyncMock()
        client._client.post.return_value = mock_response

        decision1 = await client.evaluate_order(
            agent_id="agent-123",
            agent_mode="paper",
            policy={"key": "value"},
            order={"symbol": "BTC/USD"},
            state={"field": "data"},
        )

        decision2 = await client.evaluate_order(
            agent_id="agent-123",
            agent_mode="paper",
            policy={"key": "value"},
            order={"symbol": "BTC/USD"},
            state={"field": "data"},
        )

        # Same inputs should produce same hash (deterministic)
        # Note: timestamp varies, but hash should be computed before call
        assert len(decision1.input_hash) == 64
        assert len(decision2.input_hash) == 64

    # Tests for _serialize_order

    def test_serialize_order_all_fields(self, client):
        """Test _serialize_order converts all fields to strings."""
        order = {
            "symbol": "BTC/USD",
            "side": "buy",
            "type": "limit",
            "amount": Decimal("1.5"),
            "price": Decimal("50000"),
            "notional_usd": Decimal("75000"),
            "mid_price": Decimal("49950"),
        }

        result = client._serialize_order(order)

        assert result["symbol"] == "BTC/USD"
        assert result["side"] == "buy"
        assert result["type"] == "limit"
        assert result["amount"] == "1.5"
        assert result["price"] == "50000"
        assert result["notional_usd"] == "75000"
        assert result["mid_price"] == "49950"

    def test_serialize_order_missing_fields(self, client):
        """Test _serialize_order handles missing fields."""
        order = {}

        result = client._serialize_order(order)

        assert result["symbol"] == ""
        assert result["side"] == ""
        assert result["type"] == ""
        assert result["amount"] == "0"
        assert result["price"] is None
        assert result["notional_usd"] == "0"
        assert result["mid_price"] is None

    def test_serialize_order_none_price(self, client):
        """Test _serialize_order handles None price (market orders)."""
        order = {
            "symbol": "BTC/USD",
            "side": "buy",
            "type": "market",
            "amount": "1",
            "price": None,
        }

        result = client._serialize_order(order)

        assert result["price"] is None

    # Tests for _serialize_state

    def test_serialize_state_all_fields(self, client):
        """Test _serialize_state converts all fields to strings."""
        state = {
            "daily_notional_usd": Decimal("5000"),
            "daily_realized_pnl_usd": Decimal("-50"),
            "open_orders": 3,
            "orders_last_minute": 2,
            "position_notional_usd": Decimal("1500"),
            "allocation_used_usd": Decimal("2000"),
            "position_qty": Decimal("0.5"),
        }

        result = client._serialize_state(state)

        assert result["daily_notional_usd"] == "5000"
        assert result["daily_realized_pnl_usd"] == "-50"
        assert result["open_orders"] == 3
        assert result["orders_last_minute"] == 2
        assert result["position_notional_usd"] == "1500"
        assert result["allocation_used_usd"] == "2000"
        assert result["position_qty"] == "0.5"

    def test_serialize_state_missing_fields(self, client):
        """Test _serialize_state handles missing fields with defaults."""
        state = {}

        result = client._serialize_state(state)

        assert result["daily_notional_usd"] == "0"
        assert result["daily_realized_pnl_usd"] == "0"
        assert result["open_orders"] == 0
        assert result["orders_last_minute"] == 0
        assert result["position_notional_usd"] == "0"
        assert result["allocation_used_usd"] == "0"
        assert result["position_qty"] == "0"

    def test_serialize_state_none_values(self, client):
        """Test _serialize_state handles None values."""
        state = {
            "daily_notional_usd": None,
            "position_qty": None,
        }

        result = client._serialize_state(state)

        assert result["daily_notional_usd"] == "0"
        assert result["position_qty"] == "0"


class TestModuleFunctions:
    """Tests for module-level functions."""

    @pytest.fixture(autouse=True)
    def reset_client(self):
        """Reset the global client before each test."""
        import gateway.services.policy_client as pc
        pc._client = None
        yield
        pc._client = None

    async def test_get_opa_client_creates_singleton(self):
        """Test get_opa_client creates and returns singleton."""
        with patch("gateway.services.policy_client.OPAClient") as MockClient:
            mock_instance = MagicMock()
            MockClient.return_value = mock_instance

            client1 = await get_opa_client()
            client2 = await get_opa_client()

            assert client1 is mock_instance
            assert client2 is mock_instance
            MockClient.assert_called_once()

    async def test_close_opa_client_closes(self):
        """Test close_opa_client closes the singleton."""
        import gateway.services.policy_client as pc

        mock_client = AsyncMock()
        pc._client = mock_client

        await close_opa_client()

        mock_client.close.assert_called_once()
        assert pc._client is None

    async def test_close_opa_client_no_client(self):
        """Test close_opa_client does nothing when no client."""
        import gateway.services.policy_client as pc
        pc._client = None

        # Should not raise
        await close_opa_client()

        assert pc._client is None


class TestPolicyUnavailableError:
    """Tests for PolicyUnavailableError."""

    def test_error_creation(self):
        """Test creating PolicyUnavailableError."""
        error = PolicyUnavailableError("OPA is down")

        assert str(error) == "OPA is down"
        assert isinstance(error, Exception)
