"""Unit tests for gateway services."""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import pytest_asyncio

from gateway.services.pricing import PricingService, PriceUnavailableError


class TestPricingService:
    """Tests for PricingService."""

    @pytest_asyncio.fixture
    def mock_adapter(self):
        """Create a mock exchange adapter."""
        adapter = AsyncMock()
        return adapter

    @pytest_asyncio.fixture
    def mock_settings(self):
        """Mock settings."""
        settings = MagicMock()
        settings.usd_equivalents = ["USD", "USDT", "USDC"]
        return settings

    @pytest_asyncio.fixture
    def pricing_service(self, mock_adapter, mock_settings):
        """Create a PricingService with mock adapter."""
        with patch("gateway.services.pricing.get_settings", return_value=mock_settings):
            return PricingService(mock_adapter)

    async def test_get_mid_price(self, pricing_service, mock_adapter):
        """Test getting mid price from order book."""
        from gateway.exchanges.adapter import OrderBook, OrderBookLevel

        mock_ob = OrderBook(
            symbol="BTC/USD",
            bids=[OrderBookLevel(price=Decimal("50000"), amount=Decimal("1"))],
            asks=[OrderBookLevel(price=Decimal("50100"), amount=Decimal("1"))],
            timestamp=MagicMock(),
        )
        mock_adapter.fetch_order_book.return_value = mock_ob

        mid_price = await pricing_service.get_mid_price("BTC/USD")

        assert mid_price == Decimal("50050")

    async def test_get_order_notional_usd_market_buy(self, pricing_service, mock_adapter):
        """Test calculating notional for market buy order."""
        from gateway.exchanges.adapter import OrderBook, OrderBookLevel

        mock_ob = OrderBook(
            symbol="BTC/USD",
            bids=[OrderBookLevel(price=Decimal("50000"), amount=Decimal("10"))],
            asks=[OrderBookLevel(price=Decimal("50100"), amount=Decimal("10"))],
            timestamp=MagicMock(),
        )
        mock_adapter.fetch_order_book.return_value = mock_ob

        notional, exec_price = await pricing_service.get_order_notional_usd(
            symbol="BTC/USD",
            side="buy",
            order_type="market",
            amount=Decimal("1"),
            limit_price=None,
        )

        assert notional == Decimal("50100")
        assert exec_price == Decimal("50100")

    async def test_get_order_notional_usd_market_sell(self, pricing_service, mock_adapter):
        """Test calculating notional for market sell order."""
        from gateway.exchanges.adapter import OrderBook, OrderBookLevel

        mock_ob = OrderBook(
            symbol="BTC/USD",
            bids=[OrderBookLevel(price=Decimal("50000"), amount=Decimal("10"))],
            asks=[OrderBookLevel(price=Decimal("50100"), amount=Decimal("10"))],
            timestamp=MagicMock(),
        )
        mock_adapter.fetch_order_book.return_value = mock_ob

        notional, exec_price = await pricing_service.get_order_notional_usd(
            symbol="BTC/USD",
            side="sell",
            order_type="market",
            amount=Decimal("1"),
            limit_price=None,
        )

        assert notional == Decimal("50000")
        assert exec_price == Decimal("50000")

    async def test_get_order_notional_usd_limit(self, pricing_service, mock_adapter):
        """Test calculating notional for limit order."""
        from gateway.exchanges.adapter import OrderBook, OrderBookLevel

        mock_ob = OrderBook(
            symbol="BTC/USD",
            bids=[OrderBookLevel(price=Decimal("50000"), amount=Decimal("10"))],
            asks=[OrderBookLevel(price=Decimal("50100"), amount=Decimal("10"))],
            timestamp=MagicMock(),
        )
        mock_adapter.fetch_order_book.return_value = mock_ob

        notional, exec_price = await pricing_service.get_order_notional_usd(
            symbol="BTC/USD",
            side="buy",
            order_type="limit",
            amount=Decimal("1"),
            limit_price=Decimal("49000"),
        )

        assert notional == Decimal("49000")
        assert exec_price == Decimal("49000")

    async def test_empty_order_book_raises(self, pricing_service, mock_adapter):
        """Test that empty order book raises error."""
        from gateway.exchanges.adapter import OrderBook

        mock_ob = OrderBook(
            symbol="BTC/USD",
            bids=[],
            asks=[],
            timestamp=MagicMock(),
        )
        mock_adapter.fetch_order_book.return_value = mock_ob

        with pytest.raises(PriceUnavailableError):
            await pricing_service.get_mid_price("BTC/USD")

    async def test_limit_order_no_price_raises(self, pricing_service, mock_adapter):
        """Test that limit order without price raises error."""
        with pytest.raises(PriceUnavailableError) as exc_info:
            await pricing_service.get_order_notional_usd(
                symbol="BTC/USD",
                side="buy",
                order_type="limit",
                amount=Decimal("1"),
                limit_price=None,
            )

        assert "require a price" in str(exc_info.value)

    async def test_get_execution_price_no_asks(self, pricing_service, mock_adapter):
        """Test _get_execution_price raises when no asks for buy."""
        from gateway.exchanges.adapter import OrderBook, OrderBookLevel

        mock_ob = OrderBook(
            symbol="BTC/USD",
            bids=[OrderBookLevel(price=Decimal("50000"), amount=Decimal("1"))],
            asks=[],
            timestamp=MagicMock(),
        )
        mock_adapter.fetch_order_book.return_value = mock_ob

        with pytest.raises(PriceUnavailableError) as exc_info:
            await pricing_service._get_execution_price("BTC/USD", "buy")

        assert "No asks" in str(exc_info.value)

    async def test_get_execution_price_no_bids(self, pricing_service, mock_adapter):
        """Test _get_execution_price raises when no bids for sell."""
        from gateway.exchanges.adapter import OrderBook, OrderBookLevel

        mock_ob = OrderBook(
            symbol="BTC/USD",
            bids=[],
            asks=[OrderBookLevel(price=Decimal("50100"), amount=Decimal("1"))],
            timestamp=MagicMock(),
        )
        mock_adapter.fetch_order_book.return_value = mock_ob

        with pytest.raises(PriceUnavailableError) as exc_info:
            await pricing_service._get_execution_price("BTC/USD", "sell")

        assert "No bids" in str(exc_info.value)

    async def test_order_book_caching(self, pricing_service, mock_adapter):
        """Test that order book is cached and reused."""
        from gateway.exchanges.adapter import OrderBook, OrderBookLevel

        mock_ob = OrderBook(
            symbol="BTC/USD",
            bids=[OrderBookLevel(price=Decimal("50000"), amount=Decimal("1"))],
            asks=[OrderBookLevel(price=Decimal("50100"), amount=Decimal("1"))],
            timestamp=MagicMock(),
        )
        mock_adapter.fetch_order_book.return_value = mock_ob

        # First call
        await pricing_service.get_mid_price("BTC/USD")
        # Second call should use cache
        await pricing_service.get_mid_price("BTC/USD")

        # Should only fetch once
        assert mock_adapter.fetch_order_book.call_count == 1

    async def test_fetch_order_book_error(self, pricing_service, mock_adapter):
        """Test _get_order_book raises on fetch error."""
        mock_adapter.fetch_order_book.side_effect = Exception("Network error")

        with pytest.raises(PriceUnavailableError) as exc_info:
            await pricing_service._get_order_book("BTC/USD")

        assert "Failed to fetch" in str(exc_info.value)

    def test_parse_symbol_valid(self, pricing_service):
        """Test _parse_symbol with valid symbol."""
        base, quote = pricing_service._parse_symbol("BTC/USD")

        assert base == "BTC"
        assert quote == "USD"

    def test_parse_symbol_invalid(self, pricing_service):
        """Test _parse_symbol with invalid symbol."""
        with pytest.raises(PriceUnavailableError) as exc_info:
            pricing_service._parse_symbol("BTCUSD")

        assert "Invalid symbol format" in str(exc_info.value)

    def test_is_usd_equivalent_true(self, pricing_service):
        """Test _is_usd_equivalent returns True for USD equivalents."""
        assert pricing_service._is_usd_equivalent("USD") is True
        assert pricing_service._is_usd_equivalent("USDT") is True
        assert pricing_service._is_usd_equivalent("USDC") is True
        assert pricing_service._is_usd_equivalent("usd") is True

    def test_is_usd_equivalent_false(self, pricing_service):
        """Test _is_usd_equivalent returns False for non-USD."""
        assert pricing_service._is_usd_equivalent("EUR") is False
        assert pricing_service._is_usd_equivalent("BTC") is False

    async def test_get_usd_rate_usd_equivalent(self, pricing_service):
        """Test _get_usd_rate returns 1 for USD equivalents."""
        rate = await pricing_service._get_usd_rate("USD")

        assert rate == Decimal("1")

    async def test_get_usd_rate_non_usd(self, pricing_service, mock_adapter):
        """Test _get_usd_rate gets rate for non-USD currency."""
        from gateway.exchanges.adapter import OrderBook, OrderBookLevel

        mock_market = MagicMock()
        mock_adapter.get_market.return_value = mock_market

        mock_ob = OrderBook(
            symbol="EUR/USD",
            bids=[OrderBookLevel(price=Decimal("1.10"), amount=Decimal("1000"))],
            asks=[OrderBookLevel(price=Decimal("1.11"), amount=Decimal("1000"))],
            timestamp=MagicMock(),
        )
        mock_adapter.fetch_order_book.return_value = mock_ob

        rate = await pricing_service._get_usd_rate("EUR")

        assert rate == Decimal("1.105")  # mid price

    async def test_get_usd_rate_no_market(self, pricing_service, mock_adapter):
        """Test _get_usd_rate raises when no market found."""
        mock_adapter.get_market.return_value = None

        with pytest.raises(PriceUnavailableError) as exc_info:
            await pricing_service._get_usd_rate("XYZ")

        assert "Cannot determine USD rate" in str(exc_info.value)

    async def test_get_order_notional_non_usd_quote(self, pricing_service, mock_adapter):
        """Test notional calculation with non-USD quote currency."""
        from gateway.exchanges.adapter import OrderBook, OrderBookLevel

        # Order book for BTC/EUR
        btc_eur_ob = OrderBook(
            symbol="BTC/EUR",
            bids=[OrderBookLevel(price=Decimal("45000"), amount=Decimal("10"))],
            asks=[OrderBookLevel(price=Decimal("45100"), amount=Decimal("10"))],
            timestamp=MagicMock(),
        )

        # Order book for EUR/USD
        eur_usd_ob = OrderBook(
            symbol="EUR/USD",
            bids=[OrderBookLevel(price=Decimal("1.10"), amount=Decimal("1000"))],
            asks=[OrderBookLevel(price=Decimal("1.10"), amount=Decimal("1000"))],
            timestamp=MagicMock(),
        )

        def get_ob(symbol, **kwargs):
            if symbol == "BTC/EUR":
                return btc_eur_ob
            return eur_usd_ob

        mock_adapter.fetch_order_book.side_effect = get_ob
        mock_adapter.get_market.return_value = MagicMock()

        notional, exec_price = await pricing_service.get_order_notional_usd(
            symbol="BTC/EUR",
            side="buy",
            order_type="market",
            amount=Decimal("1"),
        )

        # 45100 EUR * 1.10 USD/EUR = 49610 USD
        assert notional == Decimal("49610")
        assert exec_price == Decimal("45100")
