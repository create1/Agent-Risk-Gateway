"""Live CCXT exchange adapter for Kraken and Coinbase."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

import ccxt.async_support as ccxt

from gateway.exchanges.adapter import (
    OHLCV,
    Balance,
    ExchangeAdapter,
    ExchangeError,
    InsufficientFundsError,
    InvalidOrderError,
    MarketInfo,
    OrderBook,
    OrderBookLevel,
    OrderNotFoundError,
    OrderResult,
    OrderStatus,
    RateLimitError,
    Ticker,
    TradeInfo,
)
from gateway.logging import get_logger
from gateway.secrets import ExchangeCredentials

logger = get_logger(__name__)

SUPPORTED_EXCHANGES = {"kraken", "coinbase"}


class LiveAdapter(ExchangeAdapter):
    """
    Live exchange adapter using CCXT.

    Supports Kraken and Coinbase (Advanced Trade).
    """

    def __init__(
        self,
        exchange_id: str,
        credentials: ExchangeCredentials,
        sandbox: bool = False,
    ) -> None:
        """
        Initialize live adapter.

        Args:
            exchange_id: CCXT exchange ID (kraken or coinbase)
            credentials: Exchange API credentials
            sandbox: Whether to use sandbox/testnet mode
        """
        if exchange_id not in SUPPORTED_EXCHANGES:
            raise ValueError(
                f"Unsupported exchange: {exchange_id}. Supported: {SUPPORTED_EXCHANGES}"
            )

        self._exchange_id = exchange_id
        self._sandbox = sandbox
        self._markets: dict[str, MarketInfo] = {}

        exchange_class = getattr(ccxt, exchange_id)
        config = {
            "apiKey": credentials.api_key,
            "secret": credentials.secret,
            "enableRateLimit": True,
        }

        if credentials.password:
            config["password"] = credentials.password

        self._client: ccxt.Exchange = exchange_class(config)

        if sandbox:
            self._client.set_sandbox_mode(True)

    @property
    def exchange_id(self) -> str:
        """Exchange identifier."""
        return self._exchange_id

    async def load_markets(self) -> dict[str, MarketInfo]:
        """Load markets from exchange."""
        try:
            await self._client.load_markets()
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to load markets: {e}") from e

        for symbol, market in self._client.markets.items():
            if market.get("spot"):
                precision = market.get("precision", {})
                limits = market.get("limits", {})
                amount_limits = limits.get("amount", {})
                cost_limits = limits.get("cost", {})

                self._markets[symbol] = MarketInfo(
                    symbol=symbol,
                    base=market["base"],
                    quote=market["quote"],
                    precision_amount=precision.get("amount", 8),
                    precision_price=precision.get("price", 8),
                    min_amount=Decimal(str(amount_limits.get("min", 0) or 0)),
                    max_amount=Decimal(str(amount_limits.get("max", 0)))
                    if amount_limits.get("max")
                    else None,
                    min_notional=Decimal(str(cost_limits.get("min", 0) or 0))
                    if cost_limits.get("min")
                    else None,
                )

        return self._markets

    async def get_market(self, symbol: str) -> MarketInfo | None:
        """Get market info for symbol."""
        if not self._markets:
            await self.load_markets()
        return self._markets.get(symbol)

    async def fetch_ticker(self, symbol: str) -> Ticker:
        """Fetch ticker from exchange."""
        try:
            ticker = await self._client.fetch_ticker(symbol)
            return Ticker(
                symbol=symbol,
                bid=Decimal(str(ticker["bid"])) if ticker.get("bid") else Decimal("0"),
                ask=Decimal(str(ticker["ask"])) if ticker.get("ask") else Decimal("0"),
                last=Decimal(str(ticker["last"])) if ticker.get("last") else Decimal("0"),
                timestamp=datetime.fromtimestamp(ticker["timestamp"] / 1000, tz=UTC)
                if ticker.get("timestamp")
                else datetime.now(UTC),
            )
        except ccxt.BadSymbol as e:
            raise InvalidOrderError(f"Unknown symbol: {symbol}") from e
        except ccxt.RateLimitExceeded as e:
            raise RateLimitError(str(e)) from e
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to fetch ticker: {e}") from e

    async def fetch_order_book(self, symbol: str, limit: int = 50) -> OrderBook:
        """Fetch order book from exchange."""
        limit = min(limit, 50)
        try:
            ob = await self._client.fetch_order_book(symbol, limit)
            return OrderBook(
                symbol=symbol,
                bids=[
                    OrderBookLevel(Decimal(str(level[0])), Decimal(str(level[1])))
                    for level in ob.get("bids", [])
                ],
                asks=[
                    OrderBookLevel(Decimal(str(level[0])), Decimal(str(level[1])))
                    for level in ob.get("asks", [])
                ],
                timestamp=datetime.fromtimestamp(ob["timestamp"] / 1000, tz=UTC)
                if ob.get("timestamp")
                else datetime.now(UTC),
            )
        except ccxt.BadSymbol as e:
            raise InvalidOrderError(f"Unknown symbol: {symbol}") from e
        except ccxt.RateLimitExceeded as e:
            raise RateLimitError(str(e)) from e
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to fetch order book: {e}") from e

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1h",
        limit: int = 100,
    ) -> list[OHLCV]:
        """Fetch OHLCV from exchange."""
        limit = min(limit, 500)
        try:
            candles = await self._client.fetch_ohlcv(symbol, timeframe, limit=limit)
            return [
                OHLCV(
                    timestamp=datetime.fromtimestamp(c[0] / 1000, tz=UTC),
                    open=Decimal(str(c[1])),
                    high=Decimal(str(c[2])),
                    low=Decimal(str(c[3])),
                    close=Decimal(str(c[4])),
                    volume=Decimal(str(c[5])),
                )
                for c in candles
            ]
        except ccxt.BadSymbol as e:
            raise InvalidOrderError(f"Unknown symbol: {symbol}") from e
        except ccxt.RateLimitExceeded as e:
            raise RateLimitError(str(e)) from e
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to fetch OHLCV: {e}") from e

    async def create_order(
        self,
        symbol: str,
        side: Literal["buy", "sell"],
        order_type: Literal["market", "limit"],
        amount: Decimal,
        price: Decimal | None = None,
        client_order_id: str | None = None,
    ) -> OrderResult:
        """Create order on exchange."""
        try:
            params = {}
            if client_order_id:
                if self._exchange_id == "kraken":
                    params["clientOrderId"] = client_order_id
                elif self._exchange_id == "coinbase":
                    params["client_oid"] = client_order_id

            order = await self._client.create_order(
                symbol=symbol,
                type=order_type,
                side=side,
                amount=float(amount),
                price=float(price) if price else None,
                params=params,
            )

            return OrderResult(
                exchange_order_id=order["id"],
                client_order_id=client_order_id or order.get("clientOrderId", order["id"]),
                status=self._map_status(order.get("status", "open")),
                filled_amount=Decimal(str(order.get("filled", 0))),
                avg_fill_price=Decimal(str(order["average"])) if order.get("average") else None,
                fee=Decimal(str(order["fee"]["cost"]))
                if order.get("fee") and order["fee"].get("cost")
                else Decimal("0"),
                fee_currency=order["fee"]["currency"]
                if order.get("fee") and order["fee"].get("currency")
                else "",
                timestamp=datetime.fromtimestamp(order["timestamp"] / 1000, tz=UTC)
                if order.get("timestamp")
                else datetime.now(UTC),
            )

        except ccxt.BadSymbol as e:
            raise InvalidOrderError(f"Unknown symbol: {symbol}") from e
        except ccxt.InsufficientFunds as e:
            raise InsufficientFundsError(str(e)) from e
        except ccxt.InvalidOrder as e:
            raise InvalidOrderError(str(e)) from e
        except ccxt.RateLimitExceeded as e:
            raise RateLimitError(str(e)) from e
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to create order: {e}") from e

    async def cancel_order(self, order_id: str, symbol: str | None = None) -> bool:
        """Cancel order on exchange."""
        try:
            await self._client.cancel_order(order_id, symbol)
            return True
        except ccxt.OrderNotFound:
            return False
        except ccxt.InvalidOrder:
            return False
        except ccxt.RateLimitExceeded as e:
            raise RateLimitError(str(e)) from e
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to cancel order: {e}") from e

    async def cancel_all_orders(self, symbol: str | None = None) -> int:
        """
        Cancel all open orders on the exchange account.

        Args:
            symbol: Optional symbol filter

        Returns:
            Number of orders cancelled
        """
        try:
            if hasattr(self._client, "cancel_all_orders"):
                result = await self._client.cancel_all_orders(symbol)
                if isinstance(result, list):
                    return len(result)
                return 1

            orders = await self.fetch_open_orders(symbol)
            cancelled = 0
            for order in orders:
                try:
                    if await self.cancel_order(order.exchange_order_id, order.symbol):
                        cancelled += 1
                except ExchangeError:
                    logger.warning(
                        "cancel_order_failed",
                        order_id=order.exchange_order_id,
                    )
            return cancelled

        except ccxt.RateLimitExceeded as e:
            raise RateLimitError(str(e)) from e
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to cancel all orders: {e}") from e

    async def fetch_order(self, order_id: str, symbol: str | None = None) -> OrderStatus:
        """Fetch order status."""
        try:
            order = await self._client.fetch_order(order_id, symbol)
            return self._order_to_status(order)
        except ccxt.OrderNotFound as e:
            raise OrderNotFoundError(f"Order not found: {order_id}") from e
        except ccxt.RateLimitExceeded as e:
            raise RateLimitError(str(e)) from e
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to fetch order: {e}") from e

    async def fetch_open_orders(self, symbol: str | None = None) -> list[OrderStatus]:
        """Fetch open orders."""
        try:
            orders = await self._client.fetch_open_orders(symbol)
            return [self._order_to_status(o) for o in orders]
        except ccxt.RateLimitExceeded as e:
            raise RateLimitError(str(e)) from e
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to fetch open orders: {e}") from e

    async def fetch_my_trades(
        self,
        symbol: str | None = None,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[TradeInfo]:
        """Fetch recent trades."""
        try:
            since_ms = int(since.timestamp() * 1000) if since else None
            trades = await self._client.fetch_my_trades(symbol, since_ms, limit)

            return [
                TradeInfo(
                    trade_id=t["id"],
                    order_id=t.get("order", ""),
                    symbol=t["symbol"],
                    side=t["side"],
                    amount=Decimal(str(t["amount"])),
                    price=Decimal(str(t["price"])),
                    fee=Decimal(str(t["fee"]["cost"]))
                    if t.get("fee") and t["fee"].get("cost")
                    else Decimal("0"),
                    fee_currency=t["fee"]["currency"]
                    if t.get("fee") and t["fee"].get("currency")
                    else "",
                    timestamp=datetime.fromtimestamp(t["timestamp"] / 1000, tz=UTC)
                    if t.get("timestamp")
                    else datetime.now(UTC),
                )
                for t in trades
            ]
        except ccxt.RateLimitExceeded as e:
            raise RateLimitError(str(e)) from e
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to fetch trades: {e}") from e

    async def fetch_balance(self) -> dict[str, Balance]:
        """Fetch account balances."""
        try:
            balance = await self._client.fetch_balance()
            result = {}

            for currency, amounts in balance.items():
                if currency in ("info", "timestamp", "datetime", "free", "used", "total"):
                    continue
                if isinstance(amounts, dict):
                    result[currency] = Balance(
                        currency=currency,
                        free=Decimal(str(amounts.get("free", 0) or 0)),
                        used=Decimal(str(amounts.get("used", 0) or 0)),
                        total=Decimal(str(amounts.get("total", 0) or 0)),
                    )

            return result

        except ccxt.RateLimitExceeded as e:
            raise RateLimitError(str(e)) from e
        except ccxt.BaseError as e:
            raise ExchangeError(f"Failed to fetch balance: {e}") from e

    async def check_key_permissions(self) -> dict[str, bool]:
        """
        Check API key permissions where supported.

        Returns:
            Dict of permission name to enabled status
        """
        permissions = {
            "trade": False,
            "withdraw": False,
        }

        try:
            if self._exchange_id == "kraken":
                perms = await self._client.private_post_query_permissions()
                perms_data = perms.get("result", {}).get("permissions", {})
                permissions["trade"] = "place" in perms_data or "modify" in perms_data
                permissions["withdraw"] = "withdraw" in perms_data

        except Exception as e:
            logger.warning(
                "check_permissions_failed",
                exchange=self._exchange_id,
                error=str(e),
            )

        return permissions

    async def close(self) -> None:
        """Close exchange client."""
        await self._client.close()

    def _map_status(self, status: str) -> str:
        """Map CCXT status to our status."""
        mapping = {
            "open": "open",
            "closed": "closed",
            "canceled": "canceled",
            "cancelled": "canceled",
            "expired": "expired",
        }
        return mapping.get(status, status)

    def _order_to_status(self, order: dict) -> OrderStatus:
        """Convert CCXT order to OrderStatus."""
        trades = []
        if order.get("trades"):
            for t in order["trades"]:
                trades.append(
                    TradeInfo(
                        trade_id=t.get("id", ""),
                        order_id=order["id"],
                        symbol=t.get("symbol", order["symbol"]),
                        side=t.get("side", order["side"]),
                        amount=Decimal(str(t.get("amount", 0))),
                        price=Decimal(str(t.get("price", 0))),
                        fee=Decimal(str(t["fee"]["cost"]))
                        if t.get("fee") and t["fee"].get("cost")
                        else Decimal("0"),
                        fee_currency=t["fee"]["currency"]
                        if t.get("fee") and t["fee"].get("currency")
                        else "",
                        timestamp=datetime.fromtimestamp(t["timestamp"] / 1000, tz=UTC)
                        if t.get("timestamp")
                        else datetime.now(UTC),
                    )
                )

        return OrderStatus(
            exchange_order_id=order["id"],
            client_order_id=order.get("clientOrderId"),
            symbol=order["symbol"],
            side=order["side"],
            type=order["type"],
            amount=Decimal(str(order["amount"])),
            price=Decimal(str(order["price"])) if order.get("price") else None,
            status=self._map_status(order.get("status", "open")),
            filled_amount=Decimal(str(order.get("filled", 0))),
            remaining_amount=Decimal(str(order.get("remaining", order["amount"]))),
            avg_fill_price=Decimal(str(order["average"])) if order.get("average") else None,
            fee=Decimal(str(order["fee"]["cost"]))
            if order.get("fee") and order["fee"].get("cost")
            else Decimal("0"),
            fee_currency=order["fee"]["currency"]
            if order.get("fee") and order["fee"].get("currency")
            else "",
            timestamp=datetime.fromtimestamp(order["timestamp"] / 1000, tz=UTC)
            if order.get("timestamp")
            else datetime.now(UTC),
            trades=trades,
        )
