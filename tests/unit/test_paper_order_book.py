"""Order book levels from exchanges that append extra fields."""

from decimal import Decimal

import pytest

from gateway.exchanges.adapter import ExchangeError
from gateway.exchanges.paper import order_book_level


def test_level_uses_price_and_amount_and_ignores_timestamp():
    """Kraken levels are [price, amount, timestamp]."""
    level = order_book_level([59285.1, 0.5, 1700000000000])
    assert level.price == Decimal("59285.1")
    assert level.amount == Decimal("0.5")


def test_level_accepts_a_pair():
    """A two-field level still parses."""
    level = order_book_level(("100", "2"))
    assert level.price == Decimal("100")
    assert level.amount == Decimal("2")


def test_short_level_fails_closed():
    """A level without an amount is rejected."""
    with pytest.raises(ExchangeError):
        order_book_level([1])
