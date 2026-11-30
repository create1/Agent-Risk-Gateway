"""MCP client for Agent Risk Gateway."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

import httpx
import structlog

logger = structlog.get_logger(__name__)


@dataclass
class OrderResult:
    """Result of placing an order."""

    success: bool
    order_id: str | None = None
    status: str | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass
class GatewayStatus:
    """Gateway agent status."""

    agent_id: str
    agent_name: str
    mode: str
    status: str
    killed: bool
    kill_reason: str | None


class GatewayClient:
    """HTTP client for Agent Risk Gateway.

    Uses the HTTP API directly rather than MCP stdio transport
    for simpler integration in an async bot.
    """

    def __init__(self, gateway_url: str, agent_token: str):
        self._gateway_url = gateway_url.rstrip("/")
        self._agent_token = agent_token
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self._gateway_url,
                timeout=30.0,
                headers={"Authorization": f"Bearer {self._agent_token}"},
            )
        return self._client

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def _call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call a gateway tool via HTTP API."""
        client = await self._get_client()

        try:
            response = await client.post(
                f"/v1/agent/tools/{tool_name}",
                json=arguments,
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as e:
            logger.error(
                "gateway_call_failed",
                tool=tool_name,
                error=str(e),
            )
            return {"error": {"code": "GATEWAY_ERROR", "message": str(e)}}

    async def get_status(self) -> GatewayStatus | None:
        """Get agent status from gateway."""
        result = await self._call_tool("get_status", {})

        if "error" in result:
            logger.error("get_status_failed", error=result["error"])
            return None

        data = result.get("data", {})
        return GatewayStatus(
            agent_id=data.get("agent_id", ""),
            agent_name=data.get("agent_name", ""),
            mode=data.get("mode", ""),
            status=data.get("status", ""),
            killed=data.get("killed", False),
            kill_reason=data.get("kill_reason"),
        )

    async def get_ticker(self, symbol: str) -> dict[str, Any] | None:
        """Get ticker for a symbol."""
        result = await self._call_tool("get_ticker", {"symbol": symbol})

        if "error" in result:
            logger.warning("get_ticker_failed", symbol=symbol, error=result["error"])
            return None

        return result.get("data")

    async def place_order(
        self,
        symbol: str,
        side: Literal["buy", "sell"],
        order_type: Literal["market", "limit"],
        amount: Decimal,
        reason: str,
        price: Decimal | None = None,
        client_order_id: str | None = None,
    ) -> OrderResult:
        """Place a trading order."""
        arguments: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "type": order_type,
            "amount": str(amount),
            "reason": reason,
        }

        if price is not None:
            arguments["price"] = str(price)

        if client_order_id is not None:
            arguments["client_order_id"] = client_order_id

        result = await self._call_tool("place_order", arguments)

        if "error" in result:
            error = result["error"]
            return OrderResult(
                success=False,
                error_code=error.get("code", "UNKNOWN"),
                error_message=error.get("message", "Unknown error"),
            )

        data = result.get("data", {})
        return OrderResult(
            success=True,
            order_id=data.get("order_id"),
            status=data.get("status"),
        )

    async def get_balances(self) -> dict[str, Decimal]:
        """Get current balances."""
        result = await self._call_tool("get_balances", {})

        if "error" in result:
            logger.warning("get_balances_failed", error=result["error"])
            return {}

        data = result.get("data", {})
        balances = {}
        for b in data.get("balances", []):
            currency = b.get("currency", "")
            amount = Decimal(b.get("amount", "0"))
            balances[currency] = amount

        return balances
