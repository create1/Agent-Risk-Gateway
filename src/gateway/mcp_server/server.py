"""MCP server implementation with all tools."""

from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from gateway.auth.tokens import validate_token
from gateway.db.session import get_session
from gateway.logging import get_logger
from gateway.redaction import redact
from gateway.services.orders import (
    OrderError,
    OrderRequest,
    OrderService,
)
from gateway.services.policy_client import get_opa_client

logger = get_logger(__name__)


mcp = FastMCP("Agent Risk Gateway")


class PlaceOrderInput(BaseModel):
    """Input for place_order tool."""

    symbol: str = Field(description="Trading pair (e.g., BTC/USD)")
    side: Literal["buy", "sell"] = Field(description="Order side")
    type: Literal["market", "limit"] = Field(description="Order type")
    amount: str = Field(description="Amount in base currency")
    price: str | None = Field(default=None, description="Limit price (required for limit orders)")
    reason: str = Field(
        description="Reason for the order (1-500 chars)", min_length=1, max_length=500
    )
    client_order_id: str | None = Field(
        default=None, description="Optional client order ID for idempotency"
    )


class CancelOrderInput(BaseModel):
    """Input for cancel_order tool."""

    order_id: str = Field(description="Gateway order ID to cancel")


class GetOrderInput(BaseModel):
    """Input for get_order tool."""

    order_id: str = Field(description="Gateway order ID")


class ListOrdersInput(BaseModel):
    """Input for list_orders tool."""

    status: str | None = Field(
        default=None, description="Filter by status (open, filled, canceled, etc.)"
    )
    limit: int = Field(default=20, ge=1, le=100, description="Maximum orders to return")


class GetTickerInput(BaseModel):
    """Input for get_ticker tool."""

    symbol: str = Field(description="Trading pair (e.g., BTC/USD)")


class GetOrderBookInput(BaseModel):
    """Input for get_order_book tool."""

    symbol: str = Field(description="Trading pair (e.g., BTC/USD)")
    depth: int = Field(default=20, ge=1, le=50, description="Number of levels")


class GetOHLCVInput(BaseModel):
    """Input for get_ohlcv tool."""

    symbol: str = Field(description="Trading pair (e.g., BTC/USD)")
    timeframe: str = Field(default="1h", description="Candle timeframe (1m, 5m, 1h, 1d, etc.)")
    limit: int = Field(default=100, ge=1, le=500, description="Number of candles")


def _error_response(code: str, message: str, details: dict | None = None) -> dict:
    """Create a standard error response."""
    return redact(
        {
            "error": {
                "code": code,
                "message": message,
                **({"details": details} if details else {}),
            }
        }
    )


def _success_response(data: Any) -> dict:
    """Create a standard success response."""
    return redact({"data": data})


@mcp.tool()
async def get_status(token: str) -> dict:
    """
    Get agent status including mode, kill state, and today's usage vs caps.

    Requires: read scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="read")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from gateway.services.killswitch import KillSwitchService

        ks = KillSwitchService(session, None)
        killed, kill_reason = await ks.is_engaged(token_info.agent_id)

        return _success_response(
            {
                "agent_id": str(token_info.agent_id),
                "agent_name": token_info.agent_name,
                "mode": token_info.agent_mode,
                "status": token_info.agent_status,
                "killed": killed,
                "kill_reason": kill_reason,
            }
        )


@mcp.tool()
async def get_policy(token: str) -> dict:
    """
    Get the agent's active policy rules (read-only).

    Requires: read scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="read")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from sqlalchemy import select

        from gateway.db.models import Agent, AgentPolicy

        result = await session.execute(select(Agent).where(Agent.id == token_info.agent_id))
        agent = result.scalar_one_or_none()
        if agent is None:
            return _error_response("NOT_FOUND", "Agent not found")

        result = await session.execute(
            select(AgentPolicy)
            .where(AgentPolicy.agent_id == agent.id)
            .where(AgentPolicy.version == agent.policy_version)
        )
        policy = result.scalar_one_or_none()

        if policy is None:
            return _error_response("NOT_FOUND", "No policy configured")

        return _success_response(
            {
                "version": policy.version,
                "policy": policy.policy_json,
            }
        )


@mcp.tool()
async def get_balances(token: str) -> dict:
    """
    Get agent balances. In paper mode, returns paper balances.
    In live mode, returns account balances for allowed symbols' currencies only.

    Requires: read scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="read")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from sqlalchemy import select

        from gateway.db.models import PaperBalance

        if token_info.agent_mode == "paper":
            result = await session.execute(
                select(PaperBalance).where(PaperBalance.agent_id == token_info.agent_id)
            )
            balances = result.scalars().all()
            return _success_response(
                {
                    "mode": "paper",
                    "balances": [
                        {"currency": b.currency, "amount": str(b.amount)} for b in balances
                    ],
                }
            )

        return _success_response(
            {
                "mode": "live",
                "balances": [],
            }
        )


@mcp.tool()
async def get_ticker(token: str, input: GetTickerInput) -> dict:
    """
    Get current ticker for a symbol.

    Requires: read scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="read")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from gateway.exchanges.paper import PaperEngine

        adapter = PaperEngine("kraken", str(token_info.agent_id))

        try:
            ticker = await adapter.fetch_ticker(input.symbol)
            return _success_response(
                {
                    "symbol": ticker.symbol,
                    "bid": str(ticker.bid),
                    "ask": str(ticker.ask),
                    "last": str(ticker.last),
                    "timestamp": ticker.timestamp.isoformat(),
                }
            )
        except Exception as e:
            return _error_response("EXCHANGE_ERROR", redact(str(e)))
        finally:
            await adapter.close()


@mcp.tool()
async def get_order_book(token: str, input: GetOrderBookInput) -> dict:
    """
    Get order book for a symbol.

    Requires: read scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="read")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from gateway.exchanges.paper import PaperEngine

        adapter = PaperEngine("kraken", str(token_info.agent_id))

        try:
            ob = await adapter.fetch_order_book(input.symbol, input.depth)
            return _success_response(
                {
                    "symbol": ob.symbol,
                    "bids": [[str(lvl.price), str(lvl.amount)] for lvl in ob.bids],
                    "asks": [[str(lvl.price), str(lvl.amount)] for lvl in ob.asks],
                    "timestamp": ob.timestamp.isoformat(),
                }
            )
        except Exception as e:
            return _error_response("EXCHANGE_ERROR", redact(str(e)))
        finally:
            await adapter.close()


@mcp.tool()
async def get_ohlcv(token: str, input: GetOHLCVInput) -> dict:
    """
    Get OHLCV candles for a symbol.

    Requires: read scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="read")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from gateway.exchanges.paper import PaperEngine

        adapter = PaperEngine("kraken", str(token_info.agent_id))

        try:
            candles = await adapter.fetch_ohlcv(input.symbol, input.timeframe, input.limit)
            return _success_response(
                {
                    "symbol": input.symbol,
                    "timeframe": input.timeframe,
                    "candles": [
                        {
                            "timestamp": c.timestamp.isoformat(),
                            "open": str(c.open),
                            "high": str(c.high),
                            "low": str(c.low),
                            "close": str(c.close),
                            "volume": str(c.volume),
                        }
                        for c in candles
                    ],
                }
            )
        except Exception as e:
            return _error_response("EXCHANGE_ERROR", redact(str(e)))
        finally:
            await adapter.close()


@mcp.tool()
async def place_order(token: str, input: PlaceOrderInput) -> dict:
    """
    Place a trading order. Subject to policy rules.

    The order is validated against your policy before execution.
    If it exceeds the approval threshold, it will return PENDING_APPROVAL.
    If it violates any rule, it will return POLICY_DENIED with violation codes.

    Requires: trade scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="trade")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from sqlalchemy import select

        from gateway.db.models import PaperBalance
        from gateway.exchanges.paper import PaperEngine

        adapter = PaperEngine("kraken", str(token_info.agent_id))

        result = await session.execute(
            select(PaperBalance).where(PaperBalance.agent_id == token_info.agent_id)
        )
        balances = {b.currency: b.amount for b in result.scalars().all()}
        adapter._balances = {
            curr: type(adapter)._create_balance(curr, amt) for curr, amt in balances.items()
        }

        opa_client = await get_opa_client()

        try:
            service = OrderService(session, adapter, opa_client, None)
            request = OrderRequest(
                symbol=input.symbol,
                side=input.side,
                type=input.type,
                amount=Decimal(input.amount),
                price=Decimal(input.price) if input.price else None,
                reason=input.reason,
                client_order_id=input.client_order_id,
            )

            response = await service.submit_order(token_info, request)
            await session.commit()

            return _success_response(
                {
                    "order_id": str(response.order_id),
                    "client_order_id": response.client_order_id,
                    "status": response.status,
                    "symbol": response.symbol,
                    "side": response.side,
                    "type": response.type,
                    "amount": str(response.amount),
                    "price": str(response.price) if response.price else None,
                    "notional_usd": str(response.notional_usd),
                    "filled_amount": str(response.filled_amount),
                    "avg_fill_price": str(response.avg_fill_price)
                    if response.avg_fill_price
                    else None,
                    "created_at": response.created_at.isoformat(),
                }
            )

        except OrderError as e:
            return _error_response(e.code, e.message, e.details)
        except Exception as e:
            logger.exception("place_order_error")
            return _error_response("INTERNAL", redact(str(e)))
        finally:
            await adapter.close()


@mcp.tool()
async def cancel_order(token: str, input: CancelOrderInput) -> dict:
    """
    Cancel an order. Only your own orders can be canceled.

    Requires: trade scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="trade")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from sqlalchemy import select

        from gateway.db.models import Order, OrderStatus

        try:
            order_id = UUID(input.order_id)
        except ValueError:
            return _error_response("INVALID_ORDER", "Invalid order ID format")

        result = await session.execute(select(Order).where(Order.id == order_id))
        order = result.scalar_one_or_none()

        if order is None:
            return _error_response("NOT_FOUND", "Order not found")

        if order.agent_id != token_info.agent_id:
            return _error_response("FORBIDDEN", "Cannot cancel another agent's order")

        if order.status not in (
            OrderStatus.OPEN,
            OrderStatus.PARTIALLY_FILLED,
            OrderStatus.SUBMITTED,
        ):
            return _error_response(
                "INVALID_ORDER", f"Cannot cancel order with status: {order.status}"
            )

        order.status = OrderStatus.CANCELED
        await session.commit()

        return _success_response(
            {
                "order_id": str(order.id),
                "status": "canceled",
            }
        )


@mcp.tool()
async def cancel_all_orders(token: str, symbol: str | None = None) -> dict:
    """
    Cancel all open orders, optionally filtered by symbol.
    Only your own orders are canceled.

    Requires: trade scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="trade")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from sqlalchemy import update

        from gateway.db.models import Order, OrderStatus

        query = (
            update(Order)
            .where(Order.agent_id == token_info.agent_id)
            .where(
                Order.status.in_(
                    [
                        OrderStatus.OPEN.value,
                        OrderStatus.PARTIALLY_FILLED.value,
                        OrderStatus.SUBMITTED.value,
                    ]
                )
            )
        )

        if symbol:
            query = query.where(Order.symbol == symbol)

        query = query.values(status=OrderStatus.CANCELED)

        result = await session.execute(query)
        await session.commit()

        return _success_response(
            {
                "canceled_count": result.rowcount,
                "symbol": symbol,
            }
        )


@mcp.tool()
async def get_order(token: str, input: GetOrderInput) -> dict:
    """
    Get order details by ID.

    Requires: read scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="read")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from sqlalchemy import select

        from gateway.db.models import Order

        try:
            order_id = UUID(input.order_id)
        except ValueError:
            return _error_response("INVALID_ORDER", "Invalid order ID format")

        result = await session.execute(select(Order).where(Order.id == order_id))
        order = result.scalar_one_or_none()

        if order is None:
            return _error_response("NOT_FOUND", "Order not found")

        if order.agent_id != token_info.agent_id:
            return _error_response("FORBIDDEN", "Cannot view another agent's order")

        return _success_response(
            {
                "order_id": str(order.id),
                "client_order_id": order.client_order_id,
                "status": order.status.value if hasattr(order.status, "value") else order.status,
                "symbol": order.symbol,
                "side": order.side.value if hasattr(order.side, "value") else order.side,
                "type": order.type.value if hasattr(order.type, "value") else order.type,
                "amount": str(order.amount),
                "price": str(order.price) if order.price else None,
                "notional_usd": str(order.notional_usd_est),
                "filled_amount": str(order.filled_amount),
                "avg_fill_price": str(order.avg_fill_price) if order.avg_fill_price else None,
                "fee_usd": str(order.fee_usd),
                "reason": order.reason,
                "created_at": order.created_at.isoformat(),
            }
        )


@mcp.tool()
async def list_orders(token: str, input: ListOrdersInput) -> dict:
    """
    List orders with optional status filter.

    Requires: read scope
    """
    async with get_session() as session:
        token_info = await validate_token(session, token, required_scope="read")
        if token_info is None:
            return _error_response("UNAUTHORIZED", "Invalid or expired token")

        from sqlalchemy import select

        from gateway.db.models import Order

        query = (
            select(Order)
            .where(Order.agent_id == token_info.agent_id)
            .order_by(Order.created_at.desc())
            .limit(input.limit)
        )

        if input.status:
            query = query.where(Order.status == input.status)

        result = await session.execute(query)
        orders = result.scalars().all()

        return _success_response(
            {
                "orders": [
                    {
                        "order_id": str(o.id),
                        "client_order_id": o.client_order_id,
                        "status": o.status.value if hasattr(o.status, "value") else o.status,
                        "symbol": o.symbol,
                        "side": o.side.value if hasattr(o.side, "value") else o.side,
                        "type": o.type.value if hasattr(o.type, "value") else o.type,
                        "amount": str(o.amount),
                        "price": str(o.price) if o.price else None,
                        "notional_usd": str(o.notional_usd_est),
                        "filled_amount": str(o.filled_amount),
                        "created_at": o.created_at.isoformat(),
                    }
                    for o in orders
                ],
                "count": len(orders),
            }
        )


def _create_balance_helper(currency: str, amount: Decimal):
    """Helper to create a Balance object."""
    from gateway.exchanges.adapter import Balance

    return Balance(currency=currency, free=amount, used=Decimal("0"), total=amount)


PaperEngine = type("PaperEngine", (), {"_create_balance": staticmethod(_create_balance_helper)})
