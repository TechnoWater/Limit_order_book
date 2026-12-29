"""Unit tests for order validation and single-book matching."""

import unittest

from lob.book import OrderBook
from lob.errors import InvalidOrderError, OrderNotFoundError
from lob.models import Order, OrderStatus, OrderType, Side

SYMBOL = "TEST"


def make_order(
    order_id="O1",
    side=Side.BUY,
    order_type=OrderType.LIMIT,
    quantity=10,
    price=100,
    symbol=SYMBOL,
):
    return Order(
        order_id=order_id,
        symbol=symbol,
        side=side,
        order_type=order_type,
        quantity=quantity,
        price=price,
    )


class OrderModelTests(unittest.TestCase):
    def test_new_limit_order_defaults(self):
        order = make_order(quantity=7, price=101)
        self.assertEqual(order.remaining, 7)
        self.assertEqual(order.filled_quantity, 0)
        self.assertEqual(order.status, OrderStatus.NEW)
        self.assertIsNone(order.average_fill_price)
        self.assertTrue(order.is_open)
        self.assertEqual(
            order.to_dict(),
            {
                "order_id": "O1",
                "symbol": SYMBOL,
                "side": "buy",
                "type": "limit",
                "price": 101,
                "quantity": 7,
                "remaining": 7,
                "filled_quantity": 0,
                "status": "new",
                "average_fill_price": None,
            },
        )

    def test_market_order_has_no_price(self):
        order = make_order(order_type=OrderType.MARKET, price=None)
        self.assertIsNone(order.price)
        self.assertEqual(order.to_dict()["type"], "market")

    def test_rejects_invalid_quantity(self):
        for bad in (0, -1, 1.5, "5", True, None):
            with self.subTest(quantity=bad), self.assertRaises(InvalidOrderError):
                make_order(quantity=bad)

    def test_rejects_invalid_price(self):
        for bad in (None, 0, -10, 10.5, "100", True):
            with self.subTest(price=bad), self.assertRaises(InvalidOrderError):
                make_order(price=bad)

    def test_market_order_rejects_price(self):
        with self.assertRaises(InvalidOrderError):
            make_order(order_type=OrderType.MARKET, price=100)

    def test_rejects_invalid_identifiers_and_enums(self):
        with self.assertRaises(InvalidOrderError):
            make_order(order_id="")
        with self.assertRaises(InvalidOrderError):
            make_order(symbol="")
        with self.assertRaises(InvalidOrderError):
            make_order(side="buy")
        with self.assertRaises(InvalidOrderError):
            make_order(order_type="limit")


class OrderBookTests(unittest.TestCase):
    def setUp(self):
        self.book = OrderBook(SYMBOL)

    def seed(self, order_id, side, quantity, price):
        order = make_order(order_id=order_id, side=side, quantity=quantity, price=price)
        trades = self.book.add_order(order)
        self.assertEqual(trades, [])
        return order

    def test_resting_orders_aggregate_into_price_levels(self):
        self.seed("b1", Side.BUY, 5, 100)
        self.seed("b2", Side.BUY, 7, 100)
        self.seed("b3", Side.BUY, 4, 99)
        self.seed("s1", Side.SELL, 3, 101)
        self.seed("s2", Side.SELL, 8, 102)

        snapshot = self.book.snapshot()
        self.assertEqual(
            snapshot,
            {
                "symbol": SYMBOL,
                "bids": [
                    {"price": 100, "quantity": 12, "order_count": 2},
                    {"price": 99, "quantity": 4, "order_count": 1},
                ],
                "asks": [
                    {"price": 101, "quantity": 3, "order_count": 1},
                    {"price": 102, "quantity": 8, "order_count": 1},
                ],
                "best_bid": 100,
                "best_ask": 101,
                "spread": 1,
            },
        )
        self.assertEqual(self.book.active_order_count, 5)

    def test_depth_limits_each_side_with_best_price_first(self):
        for index, price in enumerate((100, 99, 98, 97)):
            self.seed(f"b{index}", Side.BUY, index + 1, price)
        for index, price in enumerate((101, 102, 103, 104)):
            self.seed(f"s{index}", Side.SELL, index + 1, price)

        snapshot = self.book.snapshot(depth=2)
        self.assertEqual([level["price"] for level in snapshot["bids"]], [100, 99])
        self.assertEqual([level["price"] for level in snapshot["asks"]], [101, 102])

    def test_snapshot_rejects_non_positive_depth(self):
        for bad in (0, -1, True):
            with self.subTest(depth=bad), self.assertRaises(ValueError):
                self.book.snapshot(depth=bad)

    def test_empty_book_snapshot(self):
        snapshot = self.book.snapshot()
        self.assertEqual(snapshot["bids"], [])
        self.assertEqual(snapshot["asks"], [])
        self.assertIsNone(snapshot["best_bid"])
        self.assertIsNone(snapshot["best_ask"])
        self.assertIsNone(snapshot["spread"])

    def test_fifo_priority_at_same_price(self):
        self.seed("s1", Side.SELL, 4, 101)
        self.seed("s2", Side.SELL, 6, 101)
        self.seed("s3", Side.SELL, 5, 101)

        incoming = make_order("buy", Side.BUY, quantity=11, price=101)
        trades = self.book.add_order(incoming)

        self.assertEqual([t.maker_order_id for t in trades], ["s1", "s2", "s3"])
        self.assertEqual([t.quantity for t in trades], [4, 6, 1])
        self.assertEqual([t.price for t in trades], [101, 101, 101])
        self.assertEqual(
            [t.trade_id for t in trades], ["T00000001", "T00000002", "T00000003"]
        )
        self.assertTrue(all(t.taker_order_id == "buy" for t in trades))
        self.assertTrue(all(t.aggressor_side is Side.BUY for t in trades))

        self.assertEqual(incoming.status, OrderStatus.FILLED)
        self.assertEqual(incoming.remaining, 0)
        self.assertEqual(incoming.average_fill_price, 101)
        self.assertEqual(self.book.snapshot()["asks"][0]["quantity"], 4)
        self.assertEqual(self.book.snapshot()["asks"][0]["order_count"], 1)
        self.assertEqual(self.book.active_order_count, 1)

    def test_maker_price_applies_across_multiple_levels(self):
        self.seed("s1", Side.SELL, 4, 101)
        self.seed("s2", Side.SELL, 6, 102)

        incoming = make_order("buy", Side.BUY, quantity=8, price=105)
        trades = self.book.add_order(incoming)

        self.assertEqual([(t.quantity, t.price) for t in trades], [(4, 101), (4, 102)])
        self.assertEqual(incoming.status, OrderStatus.FILLED)
        self.assertEqual(incoming.filled_notional, 4 * 101 + 4 * 102)
        self.assertEqual(incoming.average_fill_price, 101.5)
        self.assertEqual(
            self.book.snapshot()["asks"],
            [{"price": 102, "quantity": 2, "order_count": 1}],
        )
        self.assertEqual(self.book.snapshot()["bids"], [])

    def test_partial_fill_maker_stays_with_updated_quantity(self):
        maker = self.seed("s1", Side.SELL, 6, 101)
        incoming = make_order("buy", Side.BUY, quantity=2, price=101)
        trades = self.book.add_order(incoming)

        self.assertEqual(len(trades), 1)
        self.assertEqual(maker.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(maker.remaining, 4)
        self.assertEqual(maker.filled_notional, 202)
        self.assertEqual(incoming.status, OrderStatus.FILLED)
        self.assertEqual(
            self.book.snapshot()["asks"],
            [{"price": 101, "quantity": 4, "order_count": 1}],
        )
        self.assertEqual(self.book.active_order_count, 1)

    def test_crossing_limit_with_remainder_rests_on_own_side(self):
        self.seed("s1", Side.SELL, 3, 101)
        incoming = make_order("buy", Side.BUY, quantity=5, price=103)
        trades = self.book.add_order(incoming)

        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].price, 101)
        self.assertEqual(incoming.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(incoming.remaining, 2)
        self.assertEqual(incoming.filled_quantity, 3)
        self.assertEqual(incoming.average_fill_price, 101)
        self.assertEqual(
            self.book.snapshot()["bids"],
            [{"price": 103, "quantity": 2, "order_count": 1}],
        )
        self.assertEqual(self.book.snapshot()["asks"], [])
        self.assertIn("buy", self.book)

    def test_sell_limit_crosses_bid_at_bid_price(self):
        self.seed("b1", Side.BUY, 5, 100)
        incoming = make_order("sell", Side.SELL, quantity=4, price=98)
        trades = self.book.add_order(incoming)

        self.assertEqual([(t.quantity, t.price) for t in trades], [(4, 100)])
        self.assertEqual(trades[0].aggressor_side, Side.SELL)
        self.assertEqual(trades[0].maker_order_id, "b1")
        self.assertEqual(trades[0].taker_order_id, "sell")
        self.assertEqual(self.book.snapshot()["bids"][0]["quantity"], 1)

    def test_non_crossing_limit_order_simply_rests(self):
        self.seed("b1", Side.BUY, 5, 100)
        incoming = make_order("s1", Side.SELL, quantity=4, price=101)
        trades = self.book.add_order(incoming)

        self.assertEqual(trades, [])
        self.assertEqual(incoming.status, OrderStatus.NEW)
        self.assertEqual(incoming.remaining, 4)
        self.assertEqual(self.book.snapshot()["best_ask"], 101)
        self.assertEqual(self.book.snapshot()["spread"], 1)

    def test_market_buy_sweeps_levels_and_cancels_unfilled_remainder(self):
        self.seed("s1", Side.SELL, 2, 101)
        self.seed("s2", Side.SELL, 3, 102)

        incoming = make_order("m1", Side.BUY, OrderType.MARKET, 8, None)
        trades = self.book.add_order(incoming)

        self.assertEqual([(t.quantity, t.price) for t in trades], [(2, 101), (3, 102)])
        self.assertEqual(incoming.status, OrderStatus.CANCELED)
        self.assertEqual(incoming.filled_quantity, 5)
        self.assertEqual(incoming.remaining, 3)
        self.assertEqual(incoming.filled_notional, 2 * 101 + 3 * 102)
        self.assertEqual(incoming.average_fill_price, 101.6)
        self.assertFalse(incoming.is_open)
        self.assertEqual(self.book.snapshot()["asks"], [])
        self.assertEqual(self.book.snapshot()["bids"], [])
        self.assertEqual(self.book.active_order_count, 0)

    def test_market_sell_hits_bids_in_price_order(self):
        self.seed("b1", Side.BUY, 3, 100)
        self.seed("b2", Side.BUY, 4, 99)

        incoming = make_order("m1", Side.SELL, OrderType.MARKET, 5, None)
        trades = self.book.add_order(incoming)

        self.assertEqual([(t.quantity, t.price) for t in trades], [(3, 100), (2, 99)])
        self.assertEqual(incoming.status, OrderStatus.FILLED)
        self.assertEqual(
            self.book.snapshot()["bids"],
            [{"price": 99, "quantity": 2, "order_count": 1}],
        )

    def test_market_order_against_empty_book_is_canceled(self):
        incoming = make_order("m1", Side.BUY, OrderType.MARKET, 5, None)
        trades = self.book.add_order(incoming)

        self.assertEqual(trades, [])
        self.assertEqual(incoming.status, OrderStatus.CANCELED)
        self.assertEqual(incoming.filled_quantity, 0)
        self.assertEqual(incoming.remaining, 5)
        self.assertEqual(self.book.active_order_count, 0)

    def test_cancel_order_updates_level_and_book(self):
        self.seed("b1", Side.BUY, 5, 100)
        b2 = self.seed("b2", Side.BUY, 7, 100)
        self.seed("b3", Side.BUY, 2, 99)

        canceled = self.book.cancel_order("b2")

        self.assertIs(canceled, b2)
        self.assertEqual(b2.status, OrderStatus.CANCELED)
        self.assertEqual(b2.remaining, 7)
        self.assertFalse(b2.is_open)
        self.assertNotIn("b2", self.book)
        self.assertEqual(
            self.book.snapshot()["bids"],
            [
                {"price": 100, "quantity": 5, "order_count": 1},
                {"price": 99, "quantity": 2, "order_count": 1},
            ],
        )

        self.book.cancel_order("b1")
        self.book.cancel_order("b3")
        self.assertEqual(self.book.snapshot()["bids"], [])
        self.assertIsNone(self.book.best_bid)
        self.assertEqual(self.book.active_order_count, 0)

        with self.assertRaises(OrderNotFoundError):
            self.book.cancel_order("b2")

    def test_cancel_partially_filled_order(self):
        maker = self.seed("s1", Side.SELL, 5, 101)
        self.book.add_order(make_order("buy", Side.BUY, quantity=2, price=101))
        self.assertEqual(maker.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(maker.remaining, 3)

        canceled = self.book.cancel_order("s1")
        self.assertEqual(canceled.status, OrderStatus.CANCELED)
        self.assertEqual(canceled.filled_quantity, 2)
        self.assertEqual(canceled.remaining, 3)
        self.assertEqual(self.book.snapshot()["asks"], [])
        self.assertEqual(self.book.active_order_count, 0)

    def test_cancel_unknown_order(self):
        with self.assertRaises(OrderNotFoundError):
            self.book.cancel_order("missing")

    def test_rejects_mismatched_symbol_and_duplicate_active_id(self):
        with self.assertRaises(InvalidOrderError):
            self.book.add_order(make_order("x", symbol="OTHER"))

        first = make_order("dup", Side.BUY, quantity=2, price=100)
        self.book.add_order(first)
        with self.assertRaises(InvalidOrderError):
            self.book.add_order(make_order("dup", Side.BUY, quantity=2, price=100))

    def test_rejects_orders_that_are_not_new(self):
        order = make_order("x", Side.BUY, quantity=2, price=100)
        self.book.add_order(order)
        self.book.cancel_order("x")
        self.assertEqual(order.status, OrderStatus.CANCELED)
        with self.assertRaises(InvalidOrderError):
            self.book.add_order(order)

    def test_custom_trade_id_factory(self):
        counter = iter(["custom-1", "custom-2"])
        book = OrderBook(SYMBOL, trade_id_factory=lambda: next(counter))
        book.add_order(make_order("s1", Side.SELL, quantity=1, price=101))
        book.add_order(make_order("s2", Side.SELL, quantity=1, price=102))
        trades = book.add_order(make_order("buy", Side.BUY, quantity=2, price=102))
        self.assertEqual([t.trade_id for t in trades], ["custom-1", "custom-2"])

    def test_book_requires_non_empty_symbol(self):
        with self.assertRaises(ValueError):
            OrderBook("")


if __name__ == "__main__":
    unittest.main()
