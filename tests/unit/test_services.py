"""Unit tests for gateway services."""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import pytest_asyncio

from gateway.services.pricing import PricingService


class TestPricingService:
    """Tests for PricingService."""

    @pytest_asyncio.fixture
    def mock_adapter(self):
        """Create a mock exchange adapter."""
        adapter = AsyncMock()
        return adapter

    @pytest_asyncio.fixture
    def pricing_service(self, mock_adapter):
        """Create a PricingService with mock adapter."""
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
        from gateway.services.pricing import PriceUnavailableError

        mock_ob = OrderBook(
            symbol="BTC/USD",
            bids=[],
            asks=[],
            timestamp=MagicMock(),
        )
        mock_adapter.fetch_order_book.return_value = mock_ob

        with pytest.raises(PriceUnavailableError):
            await pricing_service.get_mid_price("BTC/USD")
