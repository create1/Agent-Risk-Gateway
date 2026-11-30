"""MCP stdio transport - thin proxy to gateway HTTP API.

SECURITY: This module runs alongside the agent and must NOT import:
- gateway.db (would expose database credentials)
- gateway.secrets (would expose secret store access)
- gateway.exchanges (would expose exchange access)

It is a pure HTTP client proxy that forwards tool calls to the gateway.
"""

import asyncio
import json
import os
import sys
from typing import Any

import httpx

GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8000")
AGENT_TOKEN = os.environ.get("AGENT_TOKEN", "")


async def call_gateway(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call a gateway tool via HTTP."""
    if not AGENT_TOKEN:
        return {"error": {"code": "UNAUTHORIZED", "message": "AGENT_TOKEN not set"}}

    async with httpx.AsyncClient(base_url=GATEWAY_URL, timeout=30.0) as client:
        try:
            response = await client.post(
                f"/v1/agent/tools/{tool_name}",
                json=arguments,
                headers={"Authorization": f"Bearer {AGENT_TOKEN}"},
            )
            return response.json()
        except httpx.RequestError as e:
            return {"error": {"code": "GATEWAY_ERROR", "message": str(e)}}


async def handle_message(message: dict[str, Any]) -> dict[str, Any]:
    """Handle an MCP message."""
    method = message.get("method", "")
    msg_id = message.get("id")

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "gateway-mcp-stdio", "version": "0.1.0"},
                "capabilities": {"tools": {}},
            },
        }

    if method == "tools/list":
        tools = [
            {
                "name": "get_status",
                "description": "Get agent status",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "get_policy",
                "description": "Get agent policy",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "get_balances",
                "description": "Get agent balances",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "get_ticker",
                "description": "Get ticker for a symbol",
                "inputSchema": {
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                },
            },
            {
                "name": "get_order_book",
                "description": "Get order book",
                "inputSchema": {
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}, "depth": {"type": "integer"}},
                    "required": ["symbol"],
                },
            },
            {
                "name": "get_ohlcv",
                "description": "Get OHLCV candles",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "timeframe": {"type": "string"},
                        "limit": {"type": "integer"},
                    },
                    "required": ["symbol"],
                },
            },
            {
                "name": "place_order",
                "description": "Place a trading order",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "side": {"type": "string"},
                        "type": {"type": "string"},
                        "amount": {"type": "string"},
                        "price": {"type": "string"},
                        "reason": {"type": "string"},
                        "client_order_id": {"type": "string"},
                    },
                    "required": ["symbol", "side", "type", "amount", "reason"],
                },
            },
            {
                "name": "cancel_order",
                "description": "Cancel an order",
                "inputSchema": {
                    "type": "object",
                    "properties": {"order_id": {"type": "string"}},
                    "required": ["order_id"],
                },
            },
            {
                "name": "cancel_all_orders",
                "description": "Cancel all orders",
                "inputSchema": {"type": "object", "properties": {"symbol": {"type": "string"}}},
            },
            {
                "name": "get_order",
                "description": "Get order details",
                "inputSchema": {
                    "type": "object",
                    "properties": {"order_id": {"type": "string"}},
                    "required": ["order_id"],
                },
            },
            {
                "name": "list_orders",
                "description": "List orders",
                "inputSchema": {
                    "type": "object",
                    "properties": {"status": {"type": "string"}, "limit": {"type": "integer"}},
                },
            },
        ]
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"tools": tools},
        }

    if method == "tools/call":
        params = message.get("params", {})
        tool_name = params.get("name", "")
        arguments = params.get("arguments", {})

        result = await call_gateway(tool_name, arguments)

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(result)}],
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


async def run_stdio() -> None:
    """Run the stdio transport."""
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await asyncio.get_event_loop().connect_read_pipe(lambda: protocol, sys.stdin)

    while True:
        line = await reader.readline()
        if not line:
            break

        try:
            message = json.loads(line.decode())
            response = await handle_message(message)
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
        except json.JSONDecodeError:
            error_response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
            sys.stdout.write(json.dumps(error_response) + "\n")
            sys.stdout.flush()


def main() -> None:
    """Entry point for stdio transport."""
    asyncio.run(run_stdio())


if __name__ == "__main__":
    main()
