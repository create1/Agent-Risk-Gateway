"""Exchange adapter protocol and base implementation."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal


@dataclass
class MarketInfo:
    """Market metadata from exchange."""

    symbol: str
    base: str
    quote: str
    precision_amount: int
    precision_price: int
    min_amount: Decimal
    max_amount: Decimal | None
    min_notional: Decimal | None


@dataclass
class Ticker:
    """Ticker data."""

    symbol: str
    bid: Decimal
    ask: Decimal
    last: Decimal
    timestamp: datetime


@dataclass
class OrderBookLevel:
    """Single level in order book."""

    price: Decimal
    amount: Decimal


@dataclass
class OrderBook:
    """Order book data."""

    symbol: str
    bids: list[OrderBookLevel]
    asks: list[OrderBookLevel]
    timestamp: datetime


@dataclass
class OHLCV:
    """OHLCV candle data."""

    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


@dataclass
class OrderResult:
    """Result of order placement."""

    exchange_order_id: str
    client_order_id: str
    status: str
    filled_amount: Decimal
    avg_fill_price: Decimal | None
    fee: Decimal
    fee_currency: str
    timestamp: datetime


@dataclass
class OrderStatus:
    """Current status of an order."""

    exchange_order_id: str
    client_order_id: str | None
    symbol: str
    side: str
    type: str
    amount: Decimal
    price: Decimal | None
    status: str
    filled_amount: Decimal
    remaining_amount: Decimal
    avg_fill_price: Decimal | None
    fee: Decimal
    fee_currency: str
    timestamp: datetime
    trades: list["TradeInfo"] = field(default_factory=list)


@dataclass
class TradeInfo:
    """Trade/fill information."""

    trade_id: str
    order_id: str
    symbol: str
    side: str
    amount: Decimal
    price: Decimal
    fee: Decimal
    fee_currency: str
    timestamp: datetime


@dataclass
class Balance:
    """Account balance for a currency."""

    currency: str
    free: Decimal
    used: Decimal
    total: Decimal


class ExchangeAdapter(ABC):
    """
    Protocol for exchange adapters.

    Both paper engine and live CCXT adapters implement this interface.
    """

    @property
    @abstractmethod
    def exchange_id(self) -> str:
        """Exchange identifier (e.g., 'kraken', 'coinbase')."""
        ...

    @abstractmethod
    async def load_markets(self) -> dict[str, MarketInfo]:
        """
        Load available markets from exchange.

        Returns:
            Dict mapping symbol to MarketInfo
        """
        ...

    @abstractmethod
    async def get_market(self, symbol: str) -> MarketInfo | None:
        """
        Get market info for a symbol.

        Args:
            symbol: Trading pair symbol (e.g., 'BTC/USD')

        Returns:
            MarketInfo or None if not found
        """
        ...

    @abstractmethod
    async def fetch_ticker(self, symbol: str) -> Ticker:
        """
        Fetch current ticker for a symbol.

        Args:
            symbol: Trading pair symbol

        Returns:
            Ticker data
        """
        ...

    @abstractmethod
    async def fetch_order_book(self, symbol: str, limit: int = 50) -> OrderBook:
        """
        Fetch order book for a symbol.

        Args:
            symbol: Trading pair symbol
            limit: Number of levels to fetch (max 50)

        Returns:
            OrderBook data
        """
        ...

    @abstractmethod
    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1h",
        limit: int = 100,
    ) -> list[OHLCV]:
        """
        Fetch OHLCV candles for a symbol.

        Args:
            symbol: Trading pair symbol
            timeframe: Candle timeframe (e.g., '1m', '1h', '1d')
            limit: Number of candles to fetch (max 500)

        Returns:
            List of OHLCV candles
        """
        ...

    @abstractmethod
    async def create_order(
        self,
        symbol: str,
        side: Literal["buy", "sell"],
        order_type: Literal["market", "limit"],
        amount: Decimal,
        price: Decimal | None = None,
        client_order_id: str | None = None,
    ) -> OrderResult:
        """
        Create a new order.

        Args:
            symbol: Trading pair symbol
            side: Order side (buy/sell)
            order_type: Order type (market/limit)
            amount: Order amount in base currency
            price: Limit price (required for limit orders)
            client_order_id: Client-specified order ID

        Returns:
            OrderResult with order details
        """
        ...

    @abstractmethod
    async def cancel_order(
        self,
        order_id: str,
        symbol: str | None = None,
    ) -> bool:
        """
        Cancel an order.

        Args:
            order_id: Exchange order ID
            symbol: Trading pair symbol (required by some exchanges)

        Returns:
            True if canceled successfully
        """
        ...

    @abstractmethod
    async def fetch_order(
        self,
        order_id: str,
        symbol: str | None = None,
    ) -> OrderStatus:
        """
        Fetch order status.

        Args:
            order_id: Exchange order ID
            symbol: Trading pair symbol (required by some exchanges)

        Returns:
            OrderStatus with current order state
        """
        ...

    @abstractmethod
    async def fetch_open_orders(
        self,
        symbol: str | None = None,
    ) -> list[OrderStatus]:
        """
        Fetch all open orders.

        Args:
            symbol: Optional symbol filter

        Returns:
            List of open orders
        """
        ...

    @abstractmethod
    async def fetch_my_trades(
        self,
        symbol: str | None = None,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[TradeInfo]:
        """
        Fetch recent trades.

        Args:
            symbol: Optional symbol filter
            since: Fetch trades since this timestamp
            limit: Maximum trades to fetch

        Returns:
            List of trades
        """
        ...

    @abstractmethod
    async def fetch_balance(self) -> dict[str, Balance]:
        """
        Fetch account balances.

        Returns:
            Dict mapping currency to Balance
        """
        ...

    @abstractmethod
    async def close(self) -> None:
        """Close adapter and release resources."""
        ...


class ExchangeError(Exception):
    """Base exception for exchange errors."""

    pass


class InvalidOrderError(ExchangeError):
    """Order parameters are invalid."""

    pass


class InsufficientFundsError(ExchangeError):
    """Insufficient funds for order."""

    pass


class OrderNotFoundError(ExchangeError):
    """Order not found."""

    pass


class RateLimitError(ExchangeError):
    """Rate limit exceeded."""

    pass
