"""Core data models for orders, trades, and book snapshots."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional, Tuple

from .errors import InvalidOrderError


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"

    @property
    def opposite(self) -> Side:
        return Side.SELL if self is Side.BUY else Side.BUY


class OrderType(str, Enum):
    LIMIT = "limit"
    MARKET = "market"


class OrderStatus(str, Enum):
    NEW = "new"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"


def _positive_int(name: str, value: object) -> int:
    """Validate that *value* is a strictly positive integer (not a bool)."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidOrderError(f"{name} must be a positive integer")
    return value


@dataclass
class Order:
    """A limit or market order.

    Prices are integer ticks (for example cents) and quantities are integer
    units. Floating point is deliberately avoided everywhere in the matching
    path.
    """

    order_id: str
    symbol: str
    side: Side
    order_type: OrderType
    quantity: int
    price: Optional[int] = None
    remaining: int = field(init=False)
    status: OrderStatus = field(default=OrderStatus.NEW, init=False)
    filled_notional: int = field(default=0, init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.order_id, str) or not self.order_id:
            raise InvalidOrderError("order_id must be a non-empty string")
        if not isinstance(self.symbol, str) or not self.symbol:
            raise InvalidOrderError("symbol must be a non-empty string")
        if not isinstance(self.side, Side):
            raise InvalidOrderError("side must be a Side value")
        if not isinstance(self.order_type, OrderType):
            raise InvalidOrderError("order_type must be an OrderType value")

        _positive_int("quantity", self.quantity)

        if self.order_type is OrderType.LIMIT:
            if self.price is None:
                raise InvalidOrderError("limit orders require a positive integer price")
            _positive_int("price", self.price)
        elif self.price is not None:
            raise InvalidOrderError("market orders must not include a price")

        self.remaining = self.quantity

    @property
    def filled_quantity(self) -> int:
        return self.quantity - self.remaining

    @property
    def average_fill_price(self) -> Optional[float]:
        if self.filled_quantity == 0:
            return None
        return self.filled_notional / self.filled_quantity

    @property
    def is_open(self) -> bool:
        """True while the order can still receive fills."""
        return (
            self.status in (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)
            and self.remaining > 0
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "order_id": self.order_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "type": self.order_type.value,
            "price": self.price,
            "quantity": self.quantity,
            "remaining": self.remaining,
            "filled_quantity": self.filled_quantity,
            "status": self.status.value,
            "average_fill_price": self.average_fill_price,
        }


@dataclass(frozen=True)
class Trade:
    """A single execution between a resting maker and an incoming taker."""

    trade_id: str
    symbol: str
    price: int
    quantity: int
    maker_order_id: str
    taker_order_id: str
    aggressor_side: Side

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trade_id": self.trade_id,
            "symbol": self.symbol,
            "price": self.price,
            "quantity": self.quantity,
            "maker_order_id": self.maker_order_id,
            "taker_order_id": self.taker_order_id,
            "aggressor_side": self.aggressor_side.value,
        }


@dataclass(frozen=True)
class PlacementResult:
    """The outcome of submitting an order: its final state plus any fills."""

    order: Order
    trades: Tuple[Trade, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "order": self.order.to_dict(),
            "trades": [trade.to_dict() for trade in self.trades],
        }
