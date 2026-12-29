"""Domain exceptions raised by the matching engine."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import only for type checkers
    from .models import OrderStatus


class LobError(Exception):
    """Base class for all errors raised by this package."""


class InvalidOrderError(LobError, ValueError):
    """An order failed validation."""


class UnknownSymbolError(LobError, ValueError):
    """The requested symbol is not configured on this engine."""


class OrderNotFoundError(LobError, LookupError):
    """No order with the given id is known to the engine."""

    def __init__(self, order_id: object) -> None:
        self.order_id = order_id
        super().__init__(f"order not found: {order_id!r}")


class OrderNotCancelableError(LobError):
    """The order exists but is no longer resting on the book."""

    def __init__(self, order_id: str, status: OrderStatus) -> None:
        self.order_id = order_id
        self.status = status
        super().__init__(
            f"order {order_id!r} cannot be canceled because its status is "
            f"{status.value!r}"
        )
