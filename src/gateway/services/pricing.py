"""USD pricing service."""

from decimal import Decimal
from typing import Literal

from gateway.exchanges.adapter import ExchangeAdapter, OrderBook
from gateway.logging import get_logger
from gateway.settings import get_settings

logger = get_logger(__name__)


class PriceUnavailableError(Exception):
    """Raised when price cannot be determined."""

    pass


class PricingService:
    """
    Service for USD valuation of orders.

    Handles:
    - Market orders: use best ask (buy) / best bid (sell)
    - Limit orders: use the limit price
    - USD conversion for non-USD quote currencies
    """

    def __init__(self, adapter: ExchangeAdapter) -> None:
        """
        Initialize pricing service.

        Args:
            adapter: Exchange adapter for market data
        """
        self._adapter = adapter
        self._settings = get_settings()
        self._ob_cache: dict[str, tuple[OrderBook, float]] = {}
        self._ob_max_age = 5.0

    async def get_order_notional_usd(
        self,
        symbol: str,
        side: Literal["buy", "sell"],
        order_type: Literal["market", "limit"],
        amount: Decimal,
        limit_price: Decimal | None = None,
    ) -> tuple[Decimal, Decimal]:
        """
        Calculate USD notional for an order.

        Args:
            symbol: Trading pair (e.g., 'BTC/USD')
            side: Order side
            order_type: Order type
            amount: Order amount in base currency
            limit_price: Limit price (required for limit orders)

        Returns:
            Tuple of (notional_usd, execution_price)

        Raises:
            PriceUnavailableError: If price cannot be determined
        """
        base, quote = self._parse_symbol(symbol)

        if order_type == "limit":
            if limit_price is None:
                raise PriceUnavailableError("Limit orders require a price")
            exec_price = limit_price
        else:
            exec_price = await self._get_execution_price(symbol, side)

        notional_quote = amount * exec_price

        if self._is_usd_equivalent(quote):
            notional_usd = notional_quote
        else:
            usd_rate = await self._get_usd_rate(quote)
            notional_usd = notional_quote * usd_rate

        return notional_usd, exec_price

    async def get_mid_price(self, symbol: str) -> Decimal:
        """
        Get the mid price for a symbol.

        Args:
            symbol: Trading pair

        Returns:
            Mid price

        Raises:
            PriceUnavailableError: If price cannot be determined
        """
        ob = await self._get_order_book(symbol)
        if not ob.bids or not ob.asks:
            raise PriceUnavailableError(f"No liquidity for {symbol}")

        best_bid = ob.bids[0].price
        best_ask = ob.asks[0].price
        return (best_bid + best_ask) / 2

    async def _get_execution_price(
        self,
        symbol: str,
        side: Literal["buy", "sell"],
    ) -> Decimal:
        """Get expected execution price from order book."""
        ob = await self._get_order_book(symbol)

        if side == "buy":
            if not ob.asks:
                raise PriceUnavailableError(f"No asks for {symbol}")
            return ob.asks[0].price
        else:
            if not ob.bids:
                raise PriceUnavailableError(f"No bids for {symbol}")
            return ob.bids[0].price

    async def _get_order_book(self, symbol: str) -> OrderBook:
        """Get order book, using cache if fresh."""
        import time

        now = time.time()
        if symbol in self._ob_cache:
            ob, ts = self._ob_cache[symbol]
            if now - ts < self._ob_max_age:
                return ob

        try:
            ob = await self._adapter.fetch_order_book(symbol, limit=10)
            self._ob_cache[symbol] = (ob, now)
            return ob
        except Exception as e:
            raise PriceUnavailableError(f"Failed to fetch order book for {symbol}: {e}") from e

    async def _get_usd_rate(self, currency: str) -> Decimal:
        """
        Get USD rate for a currency.

        Args:
            currency: Currency code

        Returns:
            USD rate (1 unit of currency = X USD)

        Raises:
            PriceUnavailableError: If rate cannot be determined
        """
        if self._is_usd_equivalent(currency):
            return Decimal("1")

        usd_symbols = [f"{currency}/USD", f"{currency}/USDT", f"{currency}/USDC"]

        for symbol in usd_symbols:
            try:
                market = await self._adapter.get_market(symbol)
                if market:
                    mid = await self.get_mid_price(symbol)
                    return mid
            except Exception:  # noqa: S112
                continue

        raise PriceUnavailableError(f"Cannot determine USD rate for {currency}")

    def _parse_symbol(self, symbol: str) -> tuple[str, str]:
        """Parse symbol into base and quote currencies."""
        parts = symbol.split("/")
        if len(parts) != 2:
            raise PriceUnavailableError(f"Invalid symbol format: {symbol}")
        return parts[0], parts[1]

    def _is_usd_equivalent(self, currency: str) -> bool:
        """Check if currency is a USD equivalent."""
        return currency.upper() in self._settings.usd_equivalents
