"""Tests for gateway client."""

from decimal import Decimal

import pytest
import respx
from httpx import Response

from news_trader.trading.gateway_client import GatewayClient


class TestGatewayClient:
    """Tests for GatewayClient."""

    @pytest.fixture
    def client(self):
        """Create a gateway client for testing."""
        return GatewayClient(
            gateway_url="http://localhost:8000",
            agent_token="test-token",
        )

    @respx.mock
    @pytest.mark.asyncio
    async def test_get_status_success(self, client):
        """Test successful status retrieval."""
        respx.post("http://localhost:8000/v1/agent/tools/get_status").mock(
            return_value=Response(
                200,
                json={
                    "data": {
                        "agent_id": "agent-123",
                        "agent_name": "test-agent",
                        "mode": "paper",
                        "status": "active",
                        "killed": False,
                        "kill_reason": None,
                    }
                },
            )
        )

        status = await client.get_status()
        await client.close()

        assert status is not None
        assert status.agent_id == "agent-123"
        assert status.mode == "paper"
        assert not status.killed

    @respx.mock
    @pytest.mark.asyncio
    async def test_get_status_error(self, client):
        """Test status retrieval with error."""
        respx.post("http://localhost:8000/v1/agent/tools/get_status").mock(
            return_value=Response(
                200,
                json={"error": {"code": "UNAUTHORIZED", "message": "Invalid token"}},
            )
        )

        status = await client.get_status()
        await client.close()

        assert status is None

    @respx.mock
    @pytest.mark.asyncio
    async def test_get_status_http_error(self, client):
        """Test status retrieval with HTTP error."""
        respx.post("http://localhost:8000/v1/agent/tools/get_status").mock(
            return_value=Response(500, text="Internal Server Error")
        )

        status = await client.get_status()
        await client.close()

        assert status is None

    @respx.mock
    @pytest.mark.asyncio
    async def test_get_ticker_success(self, client):
        """Test successful ticker retrieval."""
        respx.post("http://localhost:8000/v1/agent/tools/get_ticker").mock(
            return_value=Response(
                200,
                json={
                    "data": {
                        "symbol": "BTC/USD",
                        "bid": "49900.00",
                        "ask": "50100.00",
                        "last": "50000.00",
                        "timestamp": "2024-01-15T10:00:00Z",
                    }
                },
            )
        )

        ticker = await client.get_ticker("BTC/USD")
        await client.close()

        assert ticker is not None
        assert ticker["symbol"] == "BTC/USD"
        assert ticker["last"] == "50000.00"

    @respx.mock
    @pytest.mark.asyncio
    async def test_get_ticker_error(self, client):
        """Test ticker retrieval with error."""
        respx.post("http://localhost:8000/v1/agent/tools/get_ticker").mock(
            return_value=Response(
                200,
                json={"error": {"code": "INVALID_SYMBOL", "message": "Unknown symbol"}},
            )
        )

        ticker = await client.get_ticker("INVALID/USD")
        await client.close()

        assert ticker is None

    @respx.mock
    @pytest.mark.asyncio
    async def test_place_order_success(self, client):
        """Test successful order placement."""
        respx.post("http://localhost:8000/v1/agent/tools/place_order").mock(
            return_value=Response(
                200,
                json={
                    "data": {
                        "order_id": "order-123",
                        "status": "open",
                        "symbol": "BTC/USD",
                        "side": "buy",
                        "type": "market",
                        "amount": "0.001",
                    }
                },
            )
        )

        result = await client.place_order(
            symbol="BTC/USD",
            side="buy",
            order_type="market",
            amount=Decimal("0.001"),
            reason="Test order",
        )
        await client.close()

        assert result.success
        assert result.order_id == "order-123"
        assert result.status == "open"

    @respx.mock
    @pytest.mark.asyncio
    async def test_place_order_policy_denied(self, client):
        """Test order placement denied by policy."""
        respx.post("http://localhost:8000/v1/agent/tools/place_order").mock(
            return_value=Response(
                200,
                json={
                    "error": {
                        "code": "POLICY_DENIED",
                        "message": "Order exceeds max notional",
                        "details": {"violations": [{"rule": "max_notional"}]},
                    }
                },
            )
        )

        result = await client.place_order(
            symbol="BTC/USD",
            side="buy",
            order_type="market",
            amount=Decimal("100"),
            reason="Large order",
        )
        await client.close()

        assert not result.success
        assert result.error_code == "POLICY_DENIED"
        assert "max notional" in result.error_message.lower()

    @respx.mock
    @pytest.mark.asyncio
    async def test_place_order_with_all_params(self, client):
        """Test order placement with all parameters."""
        respx.post("http://localhost:8000/v1/agent/tools/place_order").mock(
            return_value=Response(
                200,
                json={
                    "data": {
                        "order_id": "order-456",
                        "status": "open",
                        "symbol": "ETH/USD",
                        "side": "sell",
                        "type": "limit",
                        "amount": "1.5",
                        "price": "3000.00",
                    }
                },
            )
        )

        result = await client.place_order(
            symbol="ETH/USD",
            side="sell",
            order_type="limit",
            amount=Decimal("1.5"),
            price=Decimal("3000.00"),
            reason="Limit sell order",
            client_order_id="my-order-456",
        )
        await client.close()

        assert result.success
        assert result.order_id == "order-456"

    @respx.mock
    @pytest.mark.asyncio
    async def test_place_order_kill_switch(self, client):
        """Test order placement when kill switch is engaged."""
        respx.post("http://localhost:8000/v1/agent/tools/place_order").mock(
            return_value=Response(
                200,
                json={
                    "error": {
                        "code": "KILL_SWITCH_ENGAGED",
                        "message": "Agent trading is halted",
                    }
                },
            )
        )

        result = await client.place_order(
            symbol="BTC/USD",
            side="buy",
            order_type="market",
            amount=Decimal("0.001"),
            reason="Test",
        )
        await client.close()

        assert not result.success
        assert result.error_code == "KILL_SWITCH_ENGAGED"

    @respx.mock
    @pytest.mark.asyncio
    async def test_get_balances_success(self, client):
        """Test successful balance retrieval."""
        respx.post("http://localhost:8000/v1/agent/tools/get_balances").mock(
            return_value=Response(
                200,
                json={
                    "data": {
                        "mode": "paper",
                        "balances": [
                            {"currency": "USD", "amount": "10000.00"},
                            {"currency": "BTC", "amount": "0.5"},
                        ],
                    }
                },
            )
        )

        balances = await client.get_balances()
        await client.close()

        assert len(balances) == 2
        assert balances["USD"] == Decimal("10000.00")
        assert balances["BTC"] == Decimal("0.5")

    @respx.mock
    @pytest.mark.asyncio
    async def test_get_balances_error(self, client):
        """Test balance retrieval with error."""
        respx.post("http://localhost:8000/v1/agent/tools/get_balances").mock(
            return_value=Response(
                200,
                json={"error": {"code": "UNAUTHORIZED", "message": "Invalid token"}},
            )
        )

        balances = await client.get_balances()
        await client.close()

        assert len(balances) == 0

    @respx.mock
    @pytest.mark.asyncio
    async def test_client_reuses_connection(self, client):
        """Test that client reuses HTTP connection."""
        respx.post("http://localhost:8000/v1/agent/tools/get_status").mock(
            return_value=Response(
                200,
                json={"data": {"agent_id": "123", "agent_name": "test", "mode": "paper", "status": "active", "killed": False}},
            )
        )

        await client.get_status()
        first_client = client._client

        await client.get_status()
        second_client = client._client

        assert first_client is second_client
        await client.close()

    @respx.mock
    @pytest.mark.asyncio
    async def test_authorization_header(self, client):
        """Test that authorization header is set correctly."""
        route = respx.post("http://localhost:8000/v1/agent/tools/get_status").mock(
            return_value=Response(200, json={"data": {"agent_id": "123", "agent_name": "test", "mode": "paper", "status": "active", "killed": False}})
        )

        await client.get_status()
        await client.close()

        assert route.called
        request = route.calls[0].request
        assert request.headers["authorization"] == "Bearer test-token"
