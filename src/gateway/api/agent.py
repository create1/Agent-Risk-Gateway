"""Agent REST API - mirrors MCP tools."""
# ruff: noqa: B008

from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from gateway.auth.tokens import TokenInfo, validate_token
from gateway.db.session import get_session
from gateway.logging import get_logger
from gateway.redaction import redact

logger = get_logger(__name__)

router = APIRouter()


class PlaceOrderRequest(BaseModel):
    """Request body for placing an order."""

    model_config = {"extra": "forbid"}

    symbol: str
    side: Literal["buy", "sell"]
    type: Literal["market", "limit"]
    amount: str
    price: str | None = None
    reason: str = Field(min_length=1, max_length=500)
    client_order_id: str | None = None


class CancelOrderRequest(BaseModel):
    """Request body for canceling an order."""

    model_config = {"extra": "forbid"}


class ListOrdersParams(BaseModel):
    """Query parameters for listing orders."""

    status: str | None = None
    limit: int = Field(default=20, ge=1, le=100)


async def get_token_info(authorization: str = Header(...)) -> TokenInfo:
    """Extract and validate token from Authorization header."""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Invalid authorization header")

    token = authorization[7:]

    async with get_session() as session:
        token_info = await validate_token(session, token)
        if token_info is None:
            raise HTTPException(status_code=401, detail="Invalid or expired token")
        return token_info


@router.get("/status")
async def get_status(token_info: TokenInfo = Depends(get_token_info)):
    """Get agent status including mode, kill state, and usage."""
    async with get_session() as session:
        from gateway.services.killswitch import KillSwitchService

        ks = KillSwitchService(session, None)
        killed, kill_reason = await ks.is_engaged(token_info.agent_id)

        return {
            "agent_id": str(token_info.agent_id),
            "agent_name": token_info.agent_name,
            "mode": token_info.agent_mode,
            "status": token_info.agent_status,
            "killed": killed,
            "kill_reason": kill_reason,
        }


@router.get("/policy")
async def get_policy(token_info: TokenInfo = Depends(get_token_info)):
    """Get the agent's active policy rules."""
    async with get_session() as session:
        from sqlalchemy import select

        from gateway.db.models import Agent, AgentPolicy

        result = await session.execute(
            select(Agent).where(Agent.id == token_info.agent_id)
        )
        agent = result.scalar_one_or_none()
        if agent is None:
            raise HTTPException(status_code=404, detail="Agent not found")

        result = await session.execute(
            select(AgentPolicy)
            .where(AgentPolicy.agent_id == agent.id)
            .where(AgentPolicy.version == agent.policy_version)
        )
        policy = result.scalar_one_or_none()

        if policy is None:
            raise HTTPException(status_code=404, detail="No policy configured")

        return {
            "version": policy.version,
            "policy": policy.policy_json,
        }


@router.get("/balances")
async def get_balances(token_info: TokenInfo = Depends(get_token_info)):
    """Get agent balances."""
    async with get_session() as session:
        from sqlalchemy import select

        from gateway.db.models import PaperBalance

        if token_info.agent_mode == "paper":
            result = await session.execute(
                select(PaperBalance).where(PaperBalance.agent_id == token_info.agent_id)
            )
            balances = result.scalars().all()
            return {
                "mode": "paper",
                "balances": [
                    {"currency": b.currency, "amount": str(b.amount)} for b in balances
                ],
            }

        return {"mode": "live", "balances": []}


@router.get("/ticker/{symbol:path}")
async def get_ticker(symbol: str, token_info: TokenInfo = Depends(get_token_info)):
    """Get ticker for a symbol."""
    from gateway.exchanges.paper import PaperEngine

    adapter = PaperEngine("kraken", str(token_info.agent_id))
    try:
        ticker = await adapter.fetch_ticker(symbol)
        return {
            "symbol": ticker.symbol,
            "bid": str(ticker.bid),
            "ask": str(ticker.ask),
            "last": str(ticker.last),
            "timestamp": ticker.timestamp.isoformat(),
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=redact(str(e))) from e
    finally:
        await adapter.close()


@router.get("/orderbook/{symbol:path}")
async def get_order_book(
    symbol: str,
    depth: int = 20,
    token_info: TokenInfo = Depends(get_token_info),
):
    """Get order book for a symbol."""
    from gateway.exchanges.paper import PaperEngine

    adapter = PaperEngine("kraken", str(token_info.agent_id))
    try:
        ob = await adapter.fetch_order_book(symbol, min(depth, 50))
        return {
            "symbol": ob.symbol,
            "bids": [[str(level.price), str(level.amount)] for level in ob.bids],
            "asks": [[str(level.price), str(level.amount)] for level in ob.asks],
            "timestamp": ob.timestamp.isoformat(),
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=redact(str(e))) from e
    finally:
        await adapter.close()


@router.get("/ohlcv/{symbol:path}")
async def get_ohlcv(
    symbol: str,
    timeframe: str = "1h",
    limit: int = 100,
    token_info: TokenInfo = Depends(get_token_info),
):
    """Get OHLCV candles for a symbol."""
    from gateway.exchanges.paper import PaperEngine

    adapter = PaperEngine("kraken", str(token_info.agent_id))
    try:
        candles = await adapter.fetch_ohlcv(symbol, timeframe, min(limit, 500))
        return {
            "symbol": symbol,
            "timeframe": timeframe,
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
    except Exception as e:
        raise HTTPException(status_code=400, detail=redact(str(e))) from e
    finally:
        await adapter.close()


@router.post("/orders")
async def place_order(
    request: PlaceOrderRequest,
    token_info: TokenInfo = Depends(get_token_info),
):
    """Place a trading order."""
    if "trade" not in token_info.scopes:
        raise HTTPException(status_code=403, detail="Token lacks trade scope")

    from gateway.exchanges.paper import PaperEngine
    from gateway.services.orders import (
        OrderError,
        OrderRequest,
        OrderService,
    )
    from gateway.services.policy_client import get_opa_client

    async with get_session() as session:
        adapter = PaperEngine("kraken", str(token_info.agent_id))
        opa_client = await get_opa_client()

        try:
            service = OrderService(session, adapter, opa_client, None)
            order_request = OrderRequest(
                symbol=request.symbol,
                side=request.side,
                type=request.type,
                amount=Decimal(request.amount),
                price=Decimal(request.price) if request.price else None,
                reason=request.reason,
                client_order_id=request.client_order_id,
            )

            response = await service.submit_order(token_info, order_request)
            await session.commit()

            return {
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
                "avg_fill_price": (
                    str(response.avg_fill_price) if response.avg_fill_price else None
                ),
                "created_at": response.created_at.isoformat(),
            }

        except OrderError as e:
            if e.code == "PENDING_APPROVAL":
                raise HTTPException(
                    status_code=202,
                    detail={
                        "code": e.code,
                        "message": e.message,
                        "approval_id": e.details.get("approval_id"),
                        "expires_at": e.details.get("expires_at"),
                    },
                ) from e
            raise HTTPException(
                status_code=400,
                detail={"code": e.code, "message": e.message, "details": e.details},
            ) from e
        finally:
            await adapter.close()


@router.delete("/orders/{order_id}")
async def cancel_order(
    order_id: str,
    token_info: TokenInfo = Depends(get_token_info),
):
    """Cancel an order."""
    if "trade" not in token_info.scopes:
        raise HTTPException(status_code=403, detail="Token lacks trade scope")

    async with get_session() as session:
        from sqlalchemy import select

        from gateway.db.models import Order, OrderStatus

        try:
            oid = UUID(order_id)
        except ValueError as err:
            raise HTTPException(status_code=400, detail="Invalid order ID format") from err

        result = await session.execute(select(Order).where(Order.id == oid))
        order = result.scalar_one_or_none()

        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")

        if order.agent_id != token_info.agent_id:
            raise HTTPException(status_code=403, detail="Cannot cancel another agent's order")

        if order.status not in (
            OrderStatus.OPEN,
            OrderStatus.PARTIALLY_FILLED,
            OrderStatus.SUBMITTED,
        ):
            raise HTTPException(
                status_code=400,
                detail=f"Cannot cancel order with status: {order.status}",
            )

        order.status = OrderStatus.CANCELED
        await session.commit()

        return {"order_id": str(order.id), "status": "canceled"}


@router.delete("/orders")
async def cancel_all_orders(
    symbol: str | None = None,
    token_info: TokenInfo = Depends(get_token_info),
):
    """Cancel all open orders."""
    if "trade" not in token_info.scopes:
        raise HTTPException(status_code=403, detail="Token lacks trade scope")

    async with get_session() as session:
        from sqlalchemy import update

        from gateway.db.models import Order, OrderStatus

        query = (
            update(Order)
            .where(Order.agent_id == token_info.agent_id)
            .where(
                Order.status.in_([
                    OrderStatus.OPEN.value,
                    OrderStatus.PARTIALLY_FILLED.value,
                    OrderStatus.SUBMITTED.value,
                ])
            )
        )

        if symbol:
            query = query.where(Order.symbol == symbol)

        query = query.values(status=OrderStatus.CANCELED)

        result = await session.execute(query)
        await session.commit()

        return {"canceled_count": result.rowcount, "symbol": symbol}


@router.get("/orders/{order_id}")
async def get_order(
    order_id: str,
    token_info: TokenInfo = Depends(get_token_info),
):
    """Get order details."""
    async with get_session() as session:
        from sqlalchemy import select

        from gateway.db.models import Order

        try:
            oid = UUID(order_id)
        except ValueError as err:
            raise HTTPException(status_code=400, detail="Invalid order ID format") from err

        result = await session.execute(select(Order).where(Order.id == oid))
        order = result.scalar_one_or_none()

        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")

        if order.agent_id != token_info.agent_id:
            raise HTTPException(status_code=403, detail="Cannot view another agent's order")

        return {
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


@router.get("/orders")
async def list_orders(
    status: str | None = None,
    limit: int = 20,
    token_info: TokenInfo = Depends(get_token_info),
):
    """List orders."""
    limit = min(limit, 100)

    async with get_session() as session:
        from sqlalchemy import select

        from gateway.db.models import Order

        query = (
            select(Order)
            .where(Order.agent_id == token_info.agent_id)
            .order_by(Order.created_at.desc())
            .limit(limit)
        )

        if status:
            query = query.where(Order.status == status)

        result = await session.execute(query)
        orders = result.scalars().all()

        return {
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


@router.post("/tools/{tool_name}")
async def call_tool(
    tool_name: str,
    arguments: dict,
    authorization: str = Header(...),
):
    """Generic tool endpoint for MCP stdio proxy."""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Invalid authorization header")

    token = authorization[7:]

    endpoint_map = {
        "get_status": ("GET", "/status"),
        "get_policy": ("GET", "/policy"),
        "get_balances": ("GET", "/balances"),
        "get_ticker": ("GET", f"/ticker/{arguments.get('symbol', '')}"),
        "get_order_book": ("GET", f"/orderbook/{arguments.get('symbol', '')}"),
        "get_ohlcv": ("GET", f"/ohlcv/{arguments.get('symbol', '')}"),
        "place_order": ("POST", "/orders"),
        "cancel_order": ("DELETE", f"/orders/{arguments.get('order_id', '')}"),
        "cancel_all_orders": ("DELETE", "/orders"),
        "get_order": ("GET", f"/orders/{arguments.get('order_id', '')}"),
        "list_orders": ("GET", "/orders"),
    }

    if tool_name not in endpoint_map:
        raise HTTPException(status_code=404, detail=f"Unknown tool: {tool_name}")

    async with get_session() as session:
        token_info = await validate_token(session, token)
        if token_info is None:
            return {"error": {"code": "UNAUTHORIZED", "message": "Invalid token"}}

    method, path = endpoint_map[tool_name]

    return {"data": {"forwarded_to": f"{method} /v1/agent{path}"}}
