"""A single-symbol limit order book with price-time priority matching."""

from __future__ import annotations

from bisect import bisect_left, insort
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional

from .errors import InvalidOrderError, OrderNotFoundError
from .models import Order, OrderStatus, OrderType, Side, Trade


@dataclass
class PriceLevel:
    """All resting orders at one price, in FIFO order."""

    price: int
    orders: Deque[Order] = field(default_factory=deque)
    total_quantity: int = 0

    def to_dict(self) -> Dict[str, int]:
        return {
            "price": self.price,
            "quantity": self.total_quantity,
            "order_count": len(self.orders),
        }


class OrderBook:
    """Resting liquidity and matching logic for one symbol.

    Bids are kept in ascending price order (best bid is last) and asks in
    ascending price order (best ask is first). Each price maps to a FIFO queue,
    so orders at the same price execute in arrival order.

    The book is intentionally small and easy to audit. Price levels are stored
    in a sorted list, which makes inserting a brand-new price level O(n) in the
    number of distinct price levels. That is a deliberate trade-off for
    clarity; see the README for production alternatives.
    """

    def __init__(
        self,
        symbol: str,
        trade_id_factory: Optional[Callable[[], str]] = None,
    ) -> None:
        if not isinstance(symbol, str) or not symbol:
            raise ValueError("symbol must be a non-empty string")
        self.symbol = symbol
        self._levels: Dict[Side, Dict[int, PriceLevel]] = {
            Side.BUY: {},
            Side.SELL: {},
        }
        self._prices: Dict[Side, List[int]] = {
            Side.BUY: [],
            Side.SELL: [],
        }
        self._index: Dict[str, Order] = {}
        self._trade_id_factory = trade_id_factory or self._next_local_trade_id
        self._local_trade_seq = 0

    # ------------------------------------------------------------------
    # Read-only views
    # ------------------------------------------------------------------
    @property
    def best_bid(self) -> Optional[int]:
        prices = self._prices[Side.BUY]
        return prices[-1] if prices else None

    @property
    def best_ask(self) -> Optional[int]:
        prices = self._prices[Side.SELL]
        return prices[0] if prices else None

    @property
    def spread(self) -> Optional[int]:
        if self.best_bid is None or self.best_ask is None:
            return None
        return self.best_ask - self.best_bid

    @property
    def active_order_count(self) -> int:
        return len(self._index)

    def __contains__(self, order_id: object) -> bool:
        return order_id in self._index

    def snapshot(self, depth: int = 10) -> Dict[str, Any]:
        """Return the top *depth* levels on each side, best prices first."""
        if isinstance(depth, bool) or not isinstance(depth, int) or depth < 1:
            raise ValueError("depth must be a positive integer")

        bid_prices = list(reversed(self._prices[Side.BUY][-depth:]))
        ask_prices = self._prices[Side.SELL][:depth]
        return {
            "symbol": self.symbol,
            "bids": [self._levels[Side.BUY][p].to_dict() for p in bid_prices],
            "asks": [self._levels[Side.SELL][p].to_dict() for p in ask_prices],
            "best_bid": self.best_bid,
            "best_ask": self.best_ask,
            "spread": self.spread,
        }

    def _next_local_trade_id(self) -> str:
        self._local_trade_seq += 1
        return f"T{self._local_trade_seq:08d}"

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    def add_order(self, order: Order) -> List[Trade]:
        """Match *order* against the book, resting any limit remainder.

        Market orders never rest: any unfilled remainder is canceled. A limit
        order can partially fill and rest, partially fill and be fully filled,
        rest untouched, or fill immediately. The returned list contains one
        trade per resting order it consumed, in execution order.
        """
        if order.symbol != self.symbol:
            raise InvalidOrderError(
                f"order symbol {order.symbol!r} does not match book "
                f"symbol {self.symbol!r}"
            )
        if order.order_id in self._index:
            raise InvalidOrderError(f"duplicate active order id: {order.order_id!r}")
        if order.status is not OrderStatus.NEW or order.remaining != order.quantity:
            raise InvalidOrderError("only new, unfilled orders can be added")

        trades = self._match(order)

        if order.remaining > 0:
            if order.order_type is OrderType.LIMIT:
                self._rest(order)
            else:
                # Market orders are immediate-or-cancel by definition here.
                order.status = OrderStatus.CANCELED

        return trades

    def cancel_order(self, order_id: str) -> Order:
        """Remove a resting order and mark it canceled."""
        order = self._index.get(order_id)
        if order is None:
            raise OrderNotFoundError(order_id)
        self._unrest(order)
        order.status = OrderStatus.CANCELED
        return order

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _match(self, order: Order) -> List[Trade]:
        trades: List[Trade] = []
        opposite = order.side.opposite

        while order.remaining > 0:
            best_price = self.best_ask if order.side is Side.BUY else self.best_bid
            if best_price is None:
                break

            if order.order_type is OrderType.LIMIT:
                # A limit order only trades at its price or better.
                if order.side is Side.BUY and order.price < best_price:
                    break
                if order.side is Side.SELL and order.price > best_price:
                    break

            level = self._levels[opposite][best_price]
            maker = level.orders[0]

            # The maker sets the price: the taker receives the resting price,
            # which for a crossing limit order is at least as good as its limit.
            fill_price = maker.price
            fill_quantity = min(order.remaining, maker.remaining)

            level.total_quantity -= fill_quantity
            order.remaining -= fill_quantity
            order.filled_notional += fill_price * fill_quantity
            maker.remaining -= fill_quantity
            maker.filled_notional += fill_price * fill_quantity

            order.status = (
                OrderStatus.FILLED
                if order.remaining == 0
                else OrderStatus.PARTIALLY_FILLED
            )
            maker.status = (
                OrderStatus.FILLED
                if maker.remaining == 0
                else OrderStatus.PARTIALLY_FILLED
            )

            trades.append(
                Trade(
                    trade_id=self._trade_id_factory(),
                    symbol=self.symbol,
                    price=fill_price,
                    quantity=fill_quantity,
                    maker_order_id=maker.order_id,
                    taker_order_id=order.order_id,
                    aggressor_side=order.side,
                )
            )

            if maker.remaining == 0:
                # remaining is already zero, so total_quantity is not reduced
                # a second time.
                self._unrest(maker)

        return trades

    def _rest(self, order: Order) -> None:
        price = order.price
        assert price is not None  # guaranteed by Order validation for limits
        side_levels = self._levels[order.side]
        level = side_levels.get(price)
        if level is None:
            level = PriceLevel(price=price)
            side_levels[price] = level
            insort(self._prices[order.side], price)
        level.orders.append(order)
        level.total_quantity += order.remaining
        self._index[order.order_id] = order

    def _unrest(self, order: Order) -> None:
        """Remove *order* from its price level, subtracting its remaining qty."""
        price = order.price
        assert price is not None
        side_levels = self._levels[order.side]
        level = side_levels[price]

        level.total_quantity -= order.remaining
        level.orders.remove(order)
        self._index.pop(order.order_id, None)

        if not level.orders:
            # Invariant: an empty level has no remaining quantity.
            assert level.total_quantity == 0
            del side_levels[price]
            prices = self._prices[order.side]
            position = bisect_left(prices, price)
            assert prices[position] == price
            prices.pop(position)
