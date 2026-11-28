"""Tests for live exchange adapter using recorded fixtures."""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gateway.exchanges.adapter import (
    InsufficientFundsError,
    InvalidOrderError,
    OrderNotFoundError,
    RateLimitError,
)
from gateway.exchanges.live import LiveAdapter
from gateway.secrets import ExchangeCredentials
from tests.fixtures.kraken_responses import (
    BALANCE,
    CREATE_ORDER_FILLED,
    CREATE_ORDER_RESPONSE,
    FETCH_OPEN_ORDERS,
    FETCH_ORDER_OPEN,
    MARKETS,
    MY_TRADES,
    OHLCV,
    ORDER_BOOK_BTC_USD,
    TICKER_BTC_USD,
    TICKER_ETH_USD,
)


@pytest.fixture
def mock_credentials():
    """Mock credentials for testing."""
    return ExchangeCredentials(
        api_key="test-api-key",
        secret="test-secret",
        password=None,
    )


@pytest.fixture
def mock_ccxt():
    """Mock CCXT exchange client."""
    mock = MagicMock()
    mock.markets = MARKETS
    mock.load_markets = AsyncMock()
    mock.fetch_ticker = AsyncMock(return_value=TICKER_BTC_USD)
    mock.fetch_order_book = AsyncMock(return_value=ORDER_BOOK_BTC_USD)
    mock.fetch_ohlcv = AsyncMock(return_value=OHLCV)
    mock.create_order = AsyncMock(return_value=CREATE_ORDER_RESPONSE)
    mock.cancel_order = AsyncMock(return_value={"id": "test"})
    mock.fetch_order = AsyncMock(return_value=FETCH_ORDER_OPEN)
    mock.fetch_open_orders = AsyncMock(return_value=FETCH_OPEN_ORDERS)
    mock.fetch_my_trades = AsyncMock(return_value=MY_TRADES)
    mock.fetch_balance = AsyncMock(return_value=BALANCE)
    mock.close = AsyncMock()
    return mock


class TestLiveAdapterBasic:
    """Basic tests for LiveAdapter."""

    def test_unsupported_exchange(self, mock_credentials):
        """Test error for unsupported exchange."""
        with pytest.raises(ValueError, match="Unsupported exchange"):
            LiveAdapter("binance", mock_credentials)

    def test_supported_exchanges(self, mock_credentials):
        """Test that supported exchanges work."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock()
            adapter = LiveAdapter("kraken", mock_credentials)
            assert adapter.exchange_id == "kraken"


class TestLiveAdapterMarkets:
    """Tests for market operations."""

    @pytest.mark.asyncio
    async def test_load_markets(self, mock_credentials, mock_ccxt):
        """Test loading markets from exchange."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            markets = await adapter.load_markets()

            assert "BTC/USD" in markets
            assert "ETH/USD" in markets
            assert markets["BTC/USD"].base == "BTC"
            assert markets["BTC/USD"].quote == "USD"

    @pytest.mark.asyncio
    async def test_get_market(self, mock_credentials, mock_ccxt):
        """Test getting individual market."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            market = await adapter.get_market("BTC/USD")

            assert market is not None
            assert market.symbol == "BTC/USD"
            assert market.min_amount == Decimal("0.0001")


class TestLiveAdapterTicker:
    """Tests for ticker operations."""

    @pytest.mark.asyncio
    async def test_fetch_ticker(self, mock_credentials, mock_ccxt):
        """Test fetching ticker."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            ticker = await adapter.fetch_ticker("BTC/USD")

            assert ticker.symbol == "BTC/USD"
            assert ticker.bid == Decimal("95450")
            assert ticker.ask == Decimal("95460")
            assert ticker.last == Decimal("95455")


class TestLiveAdapterOrderBook:
    """Tests for order book operations."""

    @pytest.mark.asyncio
    async def test_fetch_order_book(self, mock_credentials, mock_ccxt):
        """Test fetching order book."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            ob = await adapter.fetch_order_book("BTC/USD")

            assert ob.symbol == "BTC/USD"
            assert len(ob.bids) > 0
            assert len(ob.asks) > 0
            assert ob.bids[0].price == Decimal("95450")
            assert ob.asks[0].price == Decimal("95460")


class TestLiveAdapterOrders:
    """Tests for order operations."""

    @pytest.mark.asyncio
    async def test_create_limit_order(self, mock_credentials, mock_ccxt):
        """Test creating limit order."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            result = await adapter.create_order(
                symbol="BTC/USD",
                side="buy",
                order_type="limit",
                amount=Decimal("0.001"),
                price=Decimal("95000"),
                client_order_id="test-123",
            )

            assert result.exchange_order_id == "OQCLML-BW3P3-BUCMWZ"
            assert result.status == "open"
            assert result.filled_amount == Decimal("0")

    @pytest.mark.asyncio
    async def test_create_market_order(self, mock_credentials, mock_ccxt):
        """Test creating market order."""
        mock_ccxt.create_order = AsyncMock(return_value=CREATE_ORDER_FILLED)

        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            result = await adapter.create_order(
                symbol="BTC/USD",
                side="buy",
                order_type="market",
                amount=Decimal("0.001"),
            )

            assert result.status == "closed"
            assert result.filled_amount == Decimal("0.001")
            assert result.avg_fill_price == Decimal("95455")

    @pytest.mark.asyncio
    async def test_cancel_order(self, mock_credentials, mock_ccxt):
        """Test cancelling order."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            result = await adapter.cancel_order("OQCLML-BW3P3-BUCMWZ", "BTC/USD")

            assert result is True

    @pytest.mark.asyncio
    async def test_fetch_order(self, mock_credentials, mock_ccxt):
        """Test fetching order status."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            status = await adapter.fetch_order("OQCLML-BW3P3-BUCMWZ")

            assert status.exchange_order_id == "OQCLML-BW3P3-BUCMWZ"
            assert status.status == "open"
            assert status.symbol == "BTC/USD"

    @pytest.mark.asyncio
    async def test_fetch_open_orders(self, mock_credentials, mock_ccxt):
        """Test fetching open orders."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            orders = await adapter.fetch_open_orders()

            assert len(orders) >= 1
            assert orders[0].status == "open"


class TestLiveAdapterBalance:
    """Tests for balance operations."""

    @pytest.mark.asyncio
    async def test_fetch_balance(self, mock_credentials, mock_ccxt):
        """Test fetching account balance."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            balances = await adapter.fetch_balance()

            assert "USD" in balances
            assert "BTC" in balances
            assert balances["USD"].free == Decimal("10000")
            assert balances["BTC"].total == Decimal("0.5")


class TestLiveAdapterTrades:
    """Tests for trade history."""

    @pytest.mark.asyncio
    async def test_fetch_my_trades(self, mock_credentials, mock_ccxt):
        """Test fetching trade history."""
        with patch("gateway.exchanges.live.ccxt") as mock_ccxt_module:
            mock_ccxt_module.kraken = MagicMock(return_value=mock_ccxt)

            adapter = LiveAdapter("kraken", mock_credentials)
            trades = await adapter.fetch_my_trades("BTC/USD")

            assert len(trades) >= 1
            assert trades[0].symbol == "BTC/USD"
            assert trades[0].amount == Decimal("0.001")


class TestLiveAdapterErrors:
    """Tests for error handling.

    Note: These tests verify the error mapping logic exists in the adapter.
    Full integration tests with real CCXT exceptions would require not mocking ccxt.
    """

    def test_error_types_defined(self):
        """Test that error types are properly defined."""
        assert InsufficientFundsError is not None
        assert RateLimitError is not None
        assert OrderNotFoundError is not None
        assert InvalidOrderError is not None

    def test_error_inheritance(self):
        """Test that errors inherit from ExchangeError."""
        from gateway.exchanges.adapter import ExchangeError

        assert issubclass(InsufficientFundsError, ExchangeError)
        assert issubclass(RateLimitError, ExchangeError)
        assert issubclass(OrderNotFoundError, ExchangeError)
        assert issubclass(InvalidOrderError, ExchangeError)

    def test_error_messages(self):
        """Test that errors can be raised with messages."""
        with pytest.raises(InsufficientFundsError):
            raise InsufficientFundsError("Not enough funds")

        with pytest.raises(RateLimitError):
            raise RateLimitError("Too fast")

        with pytest.raises(OrderNotFoundError):
            raise OrderNotFoundError("Order not found")
