"""Recorded Kraken API responses for testing."""

MARKETS = {
    "BTC/USD": {
        "id": "XXBTZUSD",
        "symbol": "BTC/USD",
        "base": "BTC",
        "quote": "USD",
        "spot": True,
        "precision": {
            "amount": 8,
            "price": 1,
        },
        "limits": {
            "amount": {"min": 0.0001, "max": 100},
            "cost": {"min": 0.5},
        },
    },
    "ETH/USD": {
        "id": "XETHZUSD",
        "symbol": "ETH/USD",
        "base": "ETH",
        "quote": "USD",
        "spot": True,
        "precision": {
            "amount": 8,
            "price": 2,
        },
        "limits": {
            "amount": {"min": 0.001, "max": 500},
            "cost": {"min": 0.5},
        },
    },
}

TICKER_BTC_USD = {
    "symbol": "BTC/USD",
    "timestamp": 1732824000000,
    "datetime": "2024-11-28T20:00:00.000Z",
    "high": 96500.0,
    "low": 93000.0,
    "bid": 95450.0,
    "bidVolume": 1.5,
    "ask": 95460.0,
    "askVolume": 2.0,
    "vwap": 94800.0,
    "open": 93500.0,
    "close": 95455.0,
    "last": 95455.0,
    "previousClose": 93500.0,
    "change": 1955.0,
    "percentage": 2.09,
    "average": 94477.5,
    "baseVolume": 1250.5,
    "quoteVolume": 118500000.0,
}

TICKER_ETH_USD = {
    "symbol": "ETH/USD",
    "timestamp": 1732824000000,
    "datetime": "2024-11-28T20:00:00.000Z",
    "high": 3650.0,
    "low": 3480.0,
    "bid": 3580.0,
    "bidVolume": 15.5,
    "ask": 3582.0,
    "askVolume": 20.0,
    "vwap": 3550.0,
    "open": 3500.0,
    "close": 3581.0,
    "last": 3581.0,
    "change": 81.0,
    "percentage": 2.31,
    "average": 3540.5,
    "baseVolume": 15000.5,
    "quoteVolume": 53250000.0,
}

ORDER_BOOK_BTC_USD = {
    "symbol": "BTC/USD",
    "timestamp": 1732824000000,
    "datetime": "2024-11-28T20:00:00.000Z",
    "bids": [
        [95450.0, 1.5],
        [95440.0, 2.0],
        [95430.0, 1.8],
        [95420.0, 3.5],
        [95410.0, 2.2],
    ],
    "asks": [
        [95460.0, 2.0],
        [95470.0, 1.5],
        [95480.0, 3.0],
        [95490.0, 2.5],
        [95500.0, 1.0],
    ],
}

CREATE_ORDER_RESPONSE = {
    "id": "OQCLML-BW3P3-BUCMWZ",
    "clientOrderId": "test-order-123",
    "timestamp": 1732824000000,
    "datetime": "2024-11-28T20:00:00.000Z",
    "status": "open",
    "symbol": "BTC/USD",
    "type": "limit",
    "side": "buy",
    "price": 95000.0,
    "amount": 0.001,
    "cost": 0.0,
    "average": None,
    "filled": 0.0,
    "remaining": 0.001,
    "fee": {
        "cost": 0.0,
        "currency": "USD",
    },
}

CREATE_ORDER_FILLED = {
    "id": "OQCLML-BW3P3-FILLED",
    "clientOrderId": "test-order-456",
    "timestamp": 1732824000000,
    "datetime": "2024-11-28T20:00:00.000Z",
    "status": "closed",
    "symbol": "BTC/USD",
    "type": "market",
    "side": "buy",
    "price": 95455.0,
    "amount": 0.001,
    "cost": 95.455,
    "average": 95455.0,
    "filled": 0.001,
    "remaining": 0.0,
    "fee": {
        "cost": 0.24,
        "currency": "USD",
    },
    "trades": [
        {
            "id": "TQCLML-1234",
            "timestamp": 1732824000000,
            "symbol": "BTC/USD",
            "side": "buy",
            "price": 95455.0,
            "amount": 0.001,
            "cost": 95.455,
            "fee": {
                "cost": 0.24,
                "currency": "USD",
            },
        }
    ],
}

FETCH_ORDER_OPEN = {
    "id": "OQCLML-BW3P3-BUCMWZ",
    "clientOrderId": "test-order-123",
    "timestamp": 1732824000000,
    "datetime": "2024-11-28T20:00:00.000Z",
    "status": "open",
    "symbol": "BTC/USD",
    "type": "limit",
    "side": "buy",
    "price": 95000.0,
    "amount": 0.001,
    "cost": 0.0,
    "average": None,
    "filled": 0.0,
    "remaining": 0.001,
    "fee": {
        "cost": 0.0,
        "currency": "USD",
    },
    "trades": [],
}

FETCH_OPEN_ORDERS = [
    FETCH_ORDER_OPEN,
]

BALANCE = {
    "USD": {
        "free": 10000.0,
        "used": 95.0,
        "total": 10095.0,
    },
    "BTC": {
        "free": 0.5,
        "used": 0.0,
        "total": 0.5,
    },
    "ETH": {
        "free": 2.0,
        "used": 0.0,
        "total": 2.0,
    },
}

OHLCV = [
    [1732737600000, 93000.0, 93500.0, 92500.0, 93200.0, 500.5],
    [1732741200000, 93200.0, 94000.0, 93100.0, 93800.0, 450.2],
    [1732744800000, 93800.0, 95000.0, 93700.0, 94900.0, 600.8],
    [1732748400000, 94900.0, 95500.0, 94500.0, 95200.0, 550.3],
    [1732752000000, 95200.0, 95800.0, 95000.0, 95455.0, 480.1],
]

MY_TRADES = [
    {
        "id": "TQCLML-1234",
        "timestamp": 1732824000000,
        "datetime": "2024-11-28T20:00:00.000Z",
        "symbol": "BTC/USD",
        "order": "OQCLML-BW3P3-FILLED",
        "type": "market",
        "side": "buy",
        "takerOrMaker": "taker",
        "price": 95455.0,
        "amount": 0.001,
        "cost": 95.455,
        "fee": {
            "cost": 0.24,
            "currency": "USD",
        },
    },
]
