"""A small limit order book and matching engine written in pure Python."""

from .book import OrderBook, PriceLevel
from .engine import MatchingEngine
from .errors import (
    InvalidOrderError,
    LobError,
    OrderNotCancelableError,
    OrderNotFoundError,
    UnknownSymbolError,
)
from .models import (
    Order,
    OrderStatus,
    OrderType,
    PlacementResult,
    Side,
    Trade,
)

__version__ = "0.1.0"

__all__ = [
    "InvalidOrderError",
    "LobError",
    "MatchingEngine",
    "Order",
    "OrderBook",
    "OrderNotCancelableError",
    "OrderNotFoundError",
    "OrderStatus",
    "OrderType",
    "PlacementResult",
    "PriceLevel",
    "Side",
    "Trade",
    "UnknownSymbolError",
    "__version__",
]
