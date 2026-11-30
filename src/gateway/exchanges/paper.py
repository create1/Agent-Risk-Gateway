"""Paper trading engine using live market data."""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import uuid4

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
    Ticker,
    TradeInfo,
)
from gateway.logging import get_logger
from gateway.settings import get_settings

logger = get_logger(__name__)


def order_book_level(level: object) -> OrderBookLevel:
    """Read a book level. Exchanges may append a timestamp after price and amount."""
    if not isinstance(level, (list, tuple)) or len(level) < 2:
        raise ExchangeError("Order book level is missing price or amount")
    return OrderBookLevel(Decimal(str(level[0])), Decimal(str(level[1])))


@dataclass
class PaperOrder:
    """Internal paper order representation."""

    order_id: str
    client_order_id: str
    symbol: str
    side: str
    type: str
    amount: Decimal
    price: Decimal | None
    status: str
    filled_amount: Decimal
    avg_fill_price: Decimal | None
    fee: Decimal
    fee_currency: str
    created_at: datetime
    trades: list[TradeInfo] = field(default_factory=list)


class PaperEngine(ExchangeAdapter):
    """
    Paper trading engine that uses live market data.

    Implements the ExchangeAdapter protocol for simulated trading.
    """

    def __init__(
        self,
        exchange_id: str,
        agent_id: str,
        initial_balances: dict[str, Decimal] | None = None,
        slippage_bps: int | None = None,
        taker_fee_bps: int | None = None,
        maker_fee_bps: int | None = None,
    ) -> None:
        """
        Initialize paper engine.

        Args:
            exchange_id: CCXT exchange ID for market data
            agent_id: Agent ID for isolation
            initial_balances: Starting balances (defaults to allocation in USD)
            slippage_bps: Slippage in basis points (defaults to settings)
            taker_fee_bps: Taker fee in basis points (defaults to settings)
            maker_fee_bps: Maker fee in basis points (defaults to settings)
        """
        self._exchange_id = exchange_id
        self._agent_id = agent_id

        settings = get_settings()
        self._slippage_bps = (
            slippage_bps if slippage_bps is not None else settings.paper_slippage_bps
        )
        self._taker_fee_bps = (
            taker_fee_bps if taker_fee_bps is not None else settings.paper_taker_fee_bps
        )
        self._maker_fee_bps = (
            maker_fee_bps if maker_fee_bps is not None else settings.paper_maker_fee_bps
        )

        self._balances: dict[str, Balance] = {}
        if initial_balances:
            for currency, amount in initial_balances.items():
                self._balances[currency] = Balance(
                    currency=currency,
                    free=amount,
                    used=Decimal("0"),
                    total=amount,
                )

        self._orders: dict[str, PaperOrder] = {}
        self._trades: list[TradeInfo] = []
        self._markets: dict[str, MarketInfo] = {}
        self._market_data_client: ccxt.Exchange | None = None
        self._lock = asyncio.Lock()

    @property
    def exchange_id(self) -> str:
        """Exchange identifier."""
        return self._exchange_id

    async def _get_market_data_client(self) -> ccxt.Exchange:
        """Get or create the CCXT client for market data."""
        if self._market_data_client is None:
            exchange_class = getattr(ccxt, self._exchange_id, None)
            if exchange_class is None:
                raise ExchangeError(f"Unknown exchange: {self._exchange_id}")
            self._market_data_client = exchange_class(
                {
                    "enableRateLimit": True,
                }
            )
        return self._market_data_client

    async def load_markets(self) -> dict[str, MarketInfo]:
        """Load markets from exchange."""
        client = await self._get_market_data_client()
        await client.load_markets()

        for symbol, market in client.markets.items():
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
        client = await self._get_market_data_client()
        ticker = await client.fetch_ticker(symbol)
        return Ticker(
            symbol=symbol,
            bid=Decimal(str(ticker["bid"])) if ticker.get("bid") else Decimal("0"),
            ask=Decimal(str(ticker["ask"])) if ticker.get("ask") else Decimal("0"),
            last=Decimal(str(ticker["last"])) if ticker.get("last") else Decimal("0"),
            timestamp=datetime.fromtimestamp(ticker["timestamp"] / 1000, tz=UTC)
            if ticker.get("timestamp")
            else datetime.now(UTC),
        )

    async def fetch_order_book(self, symbol: str, limit: int = 50) -> OrderBook:
        """Fetch order book from exchange."""
        limit = min(limit, 50)
        client = await self._get_market_data_client()
        ob = await client.fetch_order_book(symbol, limit)

        return OrderBook(
            symbol=symbol,
            bids=[order_book_level(level) for level in ob.get("bids", [])],
            asks=[order_book_level(level) for level in ob.get("asks", [])],
            timestamp=datetime.fromtimestamp(ob["timestamp"] / 1000, tz=UTC)
            if ob.get("timestamp")
            else datetime.now(UTC),
        )

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1h",
        limit: int = 100,
    ) -> list[OHLCV]:
        """Fetch OHLCV from exchange."""
        limit = min(limit, 500)
        client = await self._get_market_data_client()
        candles = await client.fetch_ohlcv(symbol, timeframe, limit=limit)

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

    async def create_order(
        self,
        symbol: str,
        side: Literal["buy", "sell"],
        order_type: Literal["market", "limit"],
        amount: Decimal,
        price: Decimal | None = None,
        client_order_id: str | None = None,
    ) -> OrderResult:
        """Create a paper order."""
        async with self._lock:
            market = await self.get_market(symbol)
            if market is None:
                raise InvalidOrderError(f"Unknown symbol: {symbol}")

            if order_type == "limit" and price is None:
                raise InvalidOrderError("Limit orders require a price")

            if amount <= 0:
                raise InvalidOrderError("Amount must be positive")

            if market.min_amount and amount < market.min_amount:
                raise InvalidOrderError(f"Amount below minimum: {market.min_amount}")

            if market.max_amount and amount > market.max_amount:
                raise InvalidOrderError(f"Amount above maximum: {market.max_amount}")

            order_id = str(uuid4())
            coid = client_order_id or str(uuid4())
            now = datetime.now(UTC)

            order = PaperOrder(
                order_id=order_id,
                client_order_id=coid,
                symbol=symbol,
                side=side,
                type=order_type,
                amount=amount,
                price=price,
                status="open" if order_type == "limit" else "closed",
                filled_amount=Decimal("0"),
                avg_fill_price=None,
                fee=Decimal("0"),
                fee_currency=market.quote,
                created_at=now,
            )

            if order_type == "market":
                order = await self._fill_market_order(order, market)
            else:
                reserve_currency = market.quote if side == "buy" else market.base
                reserve_amount = amount * price if side == "buy" and price else amount

                if reserve_currency not in self._balances:
                    raise InsufficientFundsError(f"No {reserve_currency} balance")

                balance = self._balances[reserve_currency]
                if balance.free < reserve_amount:
                    raise InsufficientFundsError(
                        f"Insufficient {reserve_currency}: need {reserve_amount}, have {balance.free}"
                    )

                balance.free -= reserve_amount
                balance.used += reserve_amount

            self._orders[order_id] = order

            return OrderResult(
                exchange_order_id=order_id,
                client_order_id=coid,
                status=order.status,
                filled_amount=order.filled_amount,
                avg_fill_price=order.avg_fill_price,
                fee=order.fee,
                fee_currency=order.fee_currency,
                timestamp=now,
            )

    async def _fill_market_order(self, order: PaperOrder, market: MarketInfo) -> PaperOrder:
        """Fill a market order against the order book."""
        ob = await self.fetch_order_book(order.symbol, 50)
        levels = ob.asks if order.side == "buy" else ob.bids

        if not levels:
            raise ExchangeError("No liquidity in order book")

        remaining = order.amount
        total_cost = Decimal("0")
        total_filled = Decimal("0")
        trades: list[TradeInfo] = []
        now = datetime.now(UTC)

        for level in levels:
            if remaining <= 0:
                break

            fill_amount = min(remaining, level.amount)
            fill_price = level.price

            slippage = fill_price * Decimal(self._slippage_bps) / Decimal("10000")
            if order.side == "buy":
                fill_price += slippage
            else:
                fill_price -= slippage
                fill_price = max(fill_price, Decimal("0.00000001"))

            cost = fill_amount * fill_price
            fee_bps = self._taker_fee_bps
            fee = cost * Decimal(fee_bps) / Decimal("10000")

            trade = TradeInfo(
                trade_id=str(uuid4()),
                order_id=order.order_id,
                symbol=order.symbol,
                side=order.side,
                amount=fill_amount,
                price=fill_price,
                fee=fee,
                fee_currency=market.quote,
                timestamp=now,
            )
            trades.append(trade)
            self._trades.append(trade)

            total_filled += fill_amount
            total_cost += cost
            remaining -= fill_amount

            if order.side == "buy":
                self._update_balance(market.quote, -cost - fee, Decimal("0"))
                self._update_balance(market.base, fill_amount, Decimal("0"))
            else:
                self._update_balance(market.base, -fill_amount, Decimal("0"))
                self._update_balance(market.quote, cost - fee, Decimal("0"))

        if total_filled == 0:
            raise ExchangeError("Could not fill order")

        order.filled_amount = total_filled
        order.avg_fill_price = total_cost / total_filled if total_filled > 0 else None
        order.fee = sum(t.fee for t in trades)
        order.status = "closed" if remaining == 0 else "partially_filled"
        order.trades = trades

        return order

    def _update_balance(self, currency: str, free_delta: Decimal, used_delta: Decimal) -> None:
        """Update balance for a currency."""
        if currency not in self._balances:
            self._balances[currency] = Balance(
                currency=currency,
                free=Decimal("0"),
                used=Decimal("0"),
                total=Decimal("0"),
            )

        bal = self._balances[currency]
        bal.free += free_delta
        bal.used += used_delta
        bal.total = bal.free + bal.used

    async def cancel_order(self, order_id: str, symbol: str | None = None) -> bool:
        """Cancel a paper order."""
        async with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                raise OrderNotFoundError(f"Order not found: {order_id}")

            if order.status not in ("open", "partially_filled"):
                return False

            market = await self.get_market(order.symbol)
            if market is None:
                raise ExchangeError(f"Unknown symbol: {order.symbol}")

            if order.side == "buy" and order.price:
                remaining_value = (order.amount - order.filled_amount) * order.price
                self._update_balance(market.quote, remaining_value, -remaining_value)
            else:
                remaining_amount = order.amount - order.filled_amount
                self._update_balance(market.base, remaining_amount, -remaining_amount)

            order.status = "canceled"
            return True

    async def fetch_order(self, order_id: str, symbol: str | None = None) -> OrderStatus:
        """Fetch paper order status."""
        order = self._orders.get(order_id)
        if order is None:
            raise OrderNotFoundError(f"Order not found: {order_id}")

        return OrderStatus(
            exchange_order_id=order.order_id,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            type=order.type,
            amount=order.amount,
            price=order.price,
            status=order.status,
            filled_amount=order.filled_amount,
            remaining_amount=order.amount - order.filled_amount,
            avg_fill_price=order.avg_fill_price,
            fee=order.fee,
            fee_currency=order.fee_currency,
            timestamp=order.created_at,
            trades=order.trades,
        )

    async def fetch_open_orders(self, symbol: str | None = None) -> list[OrderStatus]:
        """Fetch all open paper orders."""
        result = []
        for order in self._orders.values():
            if order.status in ("open", "partially_filled"):
                if symbol is None or order.symbol == symbol:
                    result.append(await self.fetch_order(order.order_id))
        return result

    async def fetch_my_trades(
        self,
        symbol: str | None = None,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[TradeInfo]:
        """Fetch recent paper trades."""
        trades = self._trades
        if symbol:
            trades = [t for t in trades if t.symbol == symbol]
        if since:
            trades = [t for t in trades if t.timestamp >= since]
        return sorted(trades, key=lambda t: t.timestamp, reverse=True)[:limit]

    async def fetch_balance(self) -> dict[str, Balance]:
        """Fetch paper balances."""
        return dict(self._balances)

    async def check_and_fill_limit_orders(self) -> list[str]:
        """
        Check limit orders against current market and fill if price crossed.

        Called by reconciler. Returns list of filled order IDs.
        """
        filled_ids = []
        async with self._lock:
            for order_id, order in list(self._orders.items()):
                if order.status not in ("open", "partially_filled"):
                    continue
                if order.type != "limit":
                    continue
                if order.price is None:
                    continue

                try:
                    ticker = await self.fetch_ticker(order.symbol)
                except Exception as e:
                    logger.warning("paper_ticker_error", symbol=order.symbol, error=str(e))
                    continue

                should_fill = False
                if order.side == "buy" and ticker.ask <= order.price:
                    should_fill = True
                elif order.side == "sell" and ticker.bid >= order.price:
                    should_fill = True

                if should_fill:
                    market = await self.get_market(order.symbol)
                    if market is None:
                        continue

                    remaining = order.amount - order.filled_amount
                    fill_price = order.price
                    cost = remaining * fill_price
                    fee_bps = self._maker_fee_bps
                    fee = cost * Decimal(fee_bps) / Decimal("10000")

                    trade = TradeInfo(
                        trade_id=str(uuid4()),
                        order_id=order.order_id,
                        symbol=order.symbol,
                        side=order.side,
                        amount=remaining,
                        price=fill_price,
                        fee=fee,
                        fee_currency=market.quote,
                        timestamp=datetime.now(UTC),
                    )
                    order.trades.append(trade)
                    self._trades.append(trade)

                    if order.side == "buy":
                        self._update_balance(market.quote, Decimal("0"), -cost)
                        self._update_balance(market.quote, -fee, Decimal("0"))
                        self._update_balance(market.base, remaining, Decimal("0"))
                    else:
                        self._update_balance(market.base, Decimal("0"), -remaining)
                        self._update_balance(market.quote, cost - fee, Decimal("0"))

                    old_filled = order.filled_amount
                    old_avg = order.avg_fill_price or Decimal("0")
                    order.filled_amount += remaining
                    if old_filled > 0:
                        order.avg_fill_price = (
                            old_avg * old_filled + fill_price * remaining
                        ) / order.filled_amount
                    else:
                        order.avg_fill_price = fill_price
                    order.fee += fee
                    order.status = "closed"
                    filled_ids.append(order_id)

        return filled_ids

    async def close(self) -> None:
        """Close the market data client."""
        if self._market_data_client is not None:
            await self._market_data_client.close()
            self._market_data_client = None
