"""Thread-safe multi-symbol matching engine."""

from __future__ import annotations

import re
import threading
from collections import deque
from copy import deepcopy
from typing import Any, Deque, Dict, Iterable, List, Optional, Union

from .book import OrderBook
from .errors import (
    InvalidOrderError,
    OrderNotCancelableError,
    OrderNotFoundError,
    UnknownSymbolError,
)
from .models import Order, OrderType, PlacementResult, Side, Trade

MAX_BOOK_DEPTH = 100
MAX_TRADES_LIMIT = 1000
DEFAULT_TRADE_HISTORY = 10_000

_SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,19}$")


def _validate_symbol_format(symbol: object) -> str:
    if not isinstance(symbol, str):
        raise ValueError("symbol must be a string")
    normalized = symbol.strip().upper()
    if not _SYMBOL_PATTERN.fullmatch(normalized):
        raise ValueError(
            "symbol must be 1-20 characters of A-Z, 0-9, '.', '_' or '-' "
            f"and start with a letter or digit (got {symbol!r})"
        )
    return normalized


def _validate_positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


class MatchingEngine:
    """Owns one :class:`OrderBook` per symbol behind a single lock.

    All public methods are thread-safe and return detached values (order
    copies, frozen trades, plain dict snapshots), so callers can serialise
    responses without racing against the matching loop.
    """

    def __init__(
        self,
        symbols: Iterable[str] = ("BTC-USD",),
        max_trade_history: int = DEFAULT_TRADE_HISTORY,
    ) -> None:
        if isinstance(symbols, (str, bytes)):
            raise TypeError("symbols must be an iterable of symbol strings")
        normalized: List[str] = []
        seen = set()
        for symbol in symbols:
            value = _validate_symbol_format(symbol)
            if value not in seen:
                seen.add(value)
                normalized.append(value)
        if not normalized:
            raise ValueError("at least one symbol is required")
        if (
            isinstance(max_trade_history, bool)
            or not isinstance(max_trade_history, int)
            or max_trade_history <= 0
        ):
            raise ValueError("max_trade_history must be a positive integer")

        self._lock = threading.RLock()
        self._order_seq = 0
        self._trade_seq = 0
        self._orders: Dict[str, Order] = {}
        self._order_symbols: Dict[str, str] = {}
        self._trades: Deque[Trade] = deque(maxlen=max_trade_history)
        self._trades_total = 0
        self._books: Dict[str, OrderBook] = {
            symbol: OrderBook(symbol, trade_id_factory=self._next_trade_id)
            for symbol in normalized
        }

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------
    @property
    def symbols(self) -> List[str]:
        return list(self._books)

    def health(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "status": "ok",
                "symbols": list(self._books),
                "active_orders": sum(
                    book.active_order_count for book in self._books.values()
                ),
                "orders_total": len(self._orders),
                "trades_total": self._trades_total,
            }

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    def place_order(
        self,
        symbol: str,
        side: Union[Side, str],
        order_type: Union[OrderType, str],
        quantity: int,
        price: Optional[int] = None,
    ) -> PlacementResult:
        """Validate, match, and rest (if applicable) a new order."""
        with self._lock:
            normalized_symbol = self._resolve_symbol(symbol)
            parsed_side = self._parse_side(side)
            parsed_type = self._parse_order_type(order_type)

            # Validate by constructing the order before consuming an id, so
            # rejected requests do not create gaps in the sequence.
            candidate_id = f"O{self._order_seq + 1:08d}"
            order = Order(
                order_id=candidate_id,
                symbol=normalized_symbol,
                side=parsed_side,
                order_type=parsed_type,
                quantity=quantity,
                price=price,
            )
            self._order_seq += 1

            trades = self._books[normalized_symbol].add_order(order)
            self._orders[order.order_id] = order
            self._order_symbols[order.order_id] = normalized_symbol
            self._trades.extend(trades)
            self._trades_total += len(trades)

            return PlacementResult(order=deepcopy(order), trades=tuple(trades))

    def cancel_order(self, order_id: str, symbol: Optional[str] = None) -> Order:
        """Cancel a resting order and return its final state.

        Raises ``OrderNotFoundError`` for an unknown id and
        ``OrderNotCancelableError`` if the order was already filled or canceled.
        """
        with self._lock:
            normalized_symbol: Optional[str] = None
            if symbol is not None:
                normalized_symbol = self._resolve_symbol(symbol)

            if not isinstance(order_id, str) or order_id not in self._orders:
                raise OrderNotFoundError(order_id)

            stored_symbol = self._order_symbols[order_id]
            if normalized_symbol is not None and stored_symbol != normalized_symbol:
                raise OrderNotFoundError(f"{order_id} on {normalized_symbol}")

            book = self._books[stored_symbol]
            if order_id not in book:
                raise OrderNotCancelableError(order_id, self._orders[order_id].status)

            canceled = book.cancel_order(order_id)
            return deepcopy(canceled)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def get_order(self, order_id: str) -> Order:
        with self._lock:
            if not isinstance(order_id, str) or order_id not in self._orders:
                raise OrderNotFoundError(order_id)
            return deepcopy(self._orders[order_id])

    def get_book(self, symbol: str, depth: int = 10) -> Dict[str, Any]:
        if (
            isinstance(depth, bool)
            or not isinstance(depth, int)
            or depth < 1
            or depth > MAX_BOOK_DEPTH
        ):
            raise ValueError(f"depth must be an integer between 1 and {MAX_BOOK_DEPTH}")
        with self._lock:
            normalized_symbol = self._resolve_symbol(symbol)
            return self._books[normalized_symbol].snapshot(depth)

    def recent_trades(
        self, symbol: Optional[str] = None, limit: int = 50
    ) -> List[Trade]:
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 1
            or limit > MAX_TRADES_LIMIT
        ):
            raise ValueError(
                f"limit must be an integer between 1 and {MAX_TRADES_LIMIT}"
            )
        with self._lock:
            normalized_symbol: Optional[str] = None
            if symbol is not None:
                normalized_symbol = self._resolve_symbol(symbol)

            matching = [
                trade
                for trade in self._trades
                if normalized_symbol is None or trade.symbol == normalized_symbol
            ]
            return matching[-limit:]

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _next_trade_id(self) -> str:
        self._trade_seq += 1
        return f"T{self._trade_seq:08d}"

    def _resolve_symbol(self, symbol: str) -> str:
        if not isinstance(symbol, str):
            raise UnknownSymbolError("symbol must be a string")
        normalized = symbol.strip().upper()
        if normalized not in self._books:
            available = ", ".join(self._books)
            raise UnknownSymbolError(
                f"unknown symbol {symbol!r}; available symbols: {available}"
            )
        return normalized

    @staticmethod
    def _parse_side(side: Union[Side, str]) -> Side:
        if isinstance(side, Side):
            return side
        if isinstance(side, str):
            try:
                return Side(side.strip().lower())
            except ValueError:
                pass
        raise InvalidOrderError("side must be 'buy' or 'sell'")

    @staticmethod
    def _parse_order_type(order_type: Union[OrderType, str]) -> OrderType:
        if isinstance(order_type, OrderType):
            return order_type
        if isinstance(order_type, str):
            try:
                return OrderType(order_type.strip().lower())
            except ValueError:
                pass
        raise InvalidOrderError("type must be 'limit' or 'market'")
