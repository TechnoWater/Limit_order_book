"""A deterministic, scripted walkthrough of the matching engine."""

from __future__ import annotations

from typing import Any, Dict, List

from .engine import MatchingEngine
from .models import PlacementResult

SYMBOL = "BTC-USD"


def _format_levels(levels: List[Dict[str, Any]]) -> str:
    if not levels:
        return "(empty)"
    return "   ".join(
        f"{level['price']} x {level['quantity']} ({level['order_count']})"
        for level in levels
    )


def _print_book(engine: MatchingEngine, title: str) -> None:
    snapshot = engine.get_book(SYMBOL, depth=10)
    print(f"  {title}:")
    print(f"    asks  {_format_levels(snapshot['asks'])}")
    print(f"    bids  {_format_levels(snapshot['bids'])}")
    if snapshot["spread"] is not None:
        print(
            f"    best bid {snapshot['best_bid']}  |  "
            f"best ask {snapshot['best_ask']}  |  spread {snapshot['spread']}"
        )


def _report(result: PlacementResult) -> None:
    order = result.order
    detail = f"filled {order.filled_quantity}/{order.quantity}"
    if order.remaining:
        detail += f", remaining {order.remaining}"
    if order.average_fill_price is not None:
        detail += f", avg price {order.average_fill_price:.2f}"
    print(f"  {order.order_id}: {order.status.value} ({detail})")
    for trade in result.trades:
        print(
            f"    {trade.trade_id}: {trade.quantity} @ {trade.price}  "
            f"maker={trade.maker_order_id}  taker={trade.taker_order_id}  "
            f"aggressor={trade.aggressor_side.value}"
        )


def run_demo() -> None:
    """Run the scripted demo and print it to stdout."""
    engine = MatchingEngine([SYMBOL])

    print("LOB Engine demo  |  symbol BTC-USD  |  prices are integer ticks")
    print("Level format: price x quantity (resting orders)")

    print("\n1) Seed a two-sided book with five resting limit orders")
    seed_orders = [
        ("sell", 5, 10100),
        ("sell", 7, 10120),
        ("sell", 4, 10150),
        ("buy", 6, 9900),
        ("buy", 10, 9850),
    ]
    for side, quantity, price in seed_orders:
        order = engine.place_order(SYMBOL, side, "limit", quantity, price).order
        print(
            f"  {order.order_id}: {side.upper():4} {quantity:>2} @ {price}  "
            f"-> {order.status.value}"
        )
    _print_book(engine, "Book")

    print("\n2) Aggressive limit buy: 8 @ 10120 (sweeps two ask levels)")
    result = engine.place_order(SYMBOL, "buy", "limit", 8, 10120)
    _report(result)
    _print_book(engine, "Book")

    print("\n3) Another aggressive limit buy: 3 @ 10140 (takes the rest of 10120)")
    result = engine.place_order(SYMBOL, "buy", "limit", 3, 10140)
    _report(result)

    print("\n4) Passive limit sell: 5 @ 10050 (does not cross, so it rests)")
    result = engine.place_order(SYMBOL, "sell", "limit", 5, 10050)
    _report(result)
    _print_book(engine, "Book")

    print("\n5) Crossing limit buy: 9 @ 10050 (5 fill, 4 rest as the new best bid)")
    result = engine.place_order(SYMBOL, "buy", "limit", 9, 10050)
    _report(result)
    _print_book(engine, "Book")

    print("\n6) Market sell: 5 (sweeps 4 @ 10050, then 1 @ 9900)")
    result = engine.place_order(SYMBOL, "sell", "market", 5)
    _report(result)
    _print_book(engine, "Book")

    print("\n7) Cancel resting buy O00000005 (10 @ 9850)")
    canceled = engine.cancel_order("O00000005")
    print(
        f"  {canceled.order_id}: {canceled.status.value} "
        f"({canceled.remaining} unfilled)"
    )
    _print_book(engine, "Final book")

    trades = engine.recent_trades(SYMBOL, limit=20)
    print(f"\nTrade tape ({len(trades)} executions, oldest first)")
    for trade in trades:
        print(
            f"  {trade.trade_id}: {trade.quantity:>2} @ {trade.price:<5} "
            f"aggressor={trade.aggressor_side.value:<4} "
            f"maker={trade.maker_order_id}  taker={trade.taker_order_id}"
        )
