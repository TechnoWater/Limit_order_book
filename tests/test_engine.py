"""Unit tests for the multi-symbol, thread-safe matching engine."""

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from lob.engine import MatchingEngine
from lob.errors import (
    InvalidOrderError,
    OrderNotCancelableError,
    OrderNotFoundError,
    UnknownSymbolError,
)
from lob.models import OrderStatus, OrderType, Side


class EngineConfigurationTests(unittest.TestCase):
    def test_symbols_are_normalized_deduplicated_and_preserve_order(self):
        engine = MatchingEngine(["btc-usd", " BTC-USD ", "eth-usd"])
        self.assertEqual(engine.symbols, ["BTC-USD", "ETH-USD"])
        self.assertEqual(
            engine.health(),
            {
                "status": "ok",
                "symbols": ["BTC-USD", "ETH-USD"],
                "active_orders": 0,
                "orders_total": 0,
                "trades_total": 0,
            },
        )

    def test_rejects_bad_configuration(self):
        with self.assertRaises(ValueError):
            MatchingEngine([])
        with self.assertRaises(TypeError):
            MatchingEngine("BTC-USD")
        for bad_symbol in ("", "bad symbol", "A" * 21, "-LEADING", 123):
            with self.subTest(symbol=bad_symbol), self.assertRaises(ValueError):
                MatchingEngine([bad_symbol])
        for bad_history in (0, -1, True, 1.5):
            with (
                self.subTest(max_trade_history=bad_history),
                self.assertRaises(ValueError),
            ):
                MatchingEngine(["BTC-USD"], max_trade_history=bad_history)

    def test_symbols_property_returns_a_copy(self):
        engine = MatchingEngine(["BTC-USD"])
        symbols = engine.symbols
        symbols.append("DOGE-USD")
        self.assertEqual(engine.symbols, ["BTC-USD"])


class EngineOrderTests(unittest.TestCase):
    def setUp(self):
        self.engine = MatchingEngine(["BTC-USD", "ETH-USD"])

    def place(
        self,
        symbol="BTC-USD",
        side=Side.BUY,
        order_type=OrderType.LIMIT,
        quantity=1,
        price=100,
    ):
        return self.engine.place_order(symbol, side, order_type, quantity, price)

    def test_place_order_normalizes_inputs_and_assigns_sequential_ids(self):
        result = self.engine.place_order(" btc-usd ", "BUY", "LIMIT", 5, 100)
        order = result.order
        self.assertEqual(order.order_id, "O00000001")
        self.assertEqual(order.symbol, "BTC-USD")
        self.assertEqual(order.side, Side.BUY)
        self.assertEqual(order.order_type, OrderType.LIMIT)
        self.assertEqual(order.status, OrderStatus.NEW)
        self.assertEqual(order.remaining, 5)
        self.assertEqual(result.trades, ())
        self.assertEqual(result.to_dict()["order"]["order_id"], "O00000001")

    def test_enum_inputs_are_accepted(self):
        result = self.engine.place_order("BTC-USD", Side.SELL, OrderType.LIMIT, 2, 105)
        self.assertEqual(result.order.side, Side.SELL)
        self.assertEqual(result.order.order_type, OrderType.LIMIT)

    def test_rejected_orders_do_not_consume_order_ids(self):
        with self.assertRaises(InvalidOrderError):
            self.engine.place_order("BTC-USD", "hold", "limit", 1, 100)
        with self.assertRaises(InvalidOrderError):
            self.engine.place_order("BTC-USD", "buy", "stop", 1, 100)
        with self.assertRaises(InvalidOrderError):
            self.engine.place_order("BTC-USD", "buy", "limit", 0, 100)
        with self.assertRaises(InvalidOrderError):
            self.engine.place_order("BTC-USD", "buy", "limit", 1, None)
        with self.assertRaises(UnknownSymbolError):
            self.engine.place_order("DOGE-USD", "buy", "limit", 1, 100)

        first_valid = self.engine.place_order("BTC-USD", "buy", "limit", 1, 100)
        self.assertEqual(first_valid.order.order_id, "O00000001")
        self.assertEqual(self.engine.health()["orders_total"], 1)

    def test_invalid_side_and_type_values_are_rejected(self):
        for side, order_type in (
            (None, "limit"),
            (["buy"], "limit"),
            ("buy", None),
            ("buy", 3),
        ):
            with (
                self.subTest(side=side, order_type=order_type),
                self.assertRaises(InvalidOrderError),
            ):
                self.engine.place_order("BTC-USD", side, order_type, 1, 100)

    def test_returned_orders_and_snapshots_are_detached(self):
        result = self.place(quantity=5, price=100)
        result.order.remaining = 999
        snapshot = self.engine.get_book("BTC-USD")
        snapshot["bids"][0]["quantity"] = 999
        snapshot["bids"].append({"price": 1, "quantity": 1, "order_count": 1})

        stored = self.engine.get_order("O00000001")
        self.assertEqual(stored.remaining, 5)
        fresh_book = self.engine.get_book("BTC-USD")
        self.assertEqual(fresh_book["bids"][0]["quantity"], 5)
        self.assertEqual(len(fresh_book["bids"]), 1)

        stored.remaining = 123
        self.assertEqual(self.engine.get_order("O00000001").remaining, 5)

    def test_multi_symbol_books_are_isolated(self):
        btc = self.engine.place_order("BTC-USD", "buy", "limit", 5, 100)
        eth = self.engine.place_order("ETH-USD", "sell", "limit", 3, 200)

        self.assertEqual(btc.trades, ())
        self.assertEqual(eth.trades, ())
        self.assertEqual(self.engine.get_book("BTC-USD")["bids"][0]["price"], 100)
        self.assertEqual(self.engine.get_book("BTC-USD")["asks"], [])
        self.assertEqual(self.engine.get_book("ETH-USD")["asks"][0]["price"], 200)
        self.assertEqual(self.engine.get_book("ETH-USD")["bids"], [])
        self.assertEqual(btc.order.order_id, "O00000001")
        self.assertEqual(eth.order.order_id, "O00000002")

        cross = self.engine.place_order("BTC-USD", "sell", "market", 1)
        self.assertEqual(cross.trades[0].symbol, "BTC-USD")
        self.assertEqual(self.engine.get_book("ETH-USD")["asks"][0]["quantity"], 3)

    def test_market_order_never_rests(self):
        result = self.engine.place_order("BTC-USD", "buy", "market", 4)
        self.assertEqual(result.order.status, OrderStatus.CANCELED)
        self.assertEqual(result.order.filled_quantity, 0)
        self.assertEqual(result.trades, ())
        self.assertEqual(self.engine.get_book("BTC-USD")["bids"], [])
        self.assertEqual(self.engine.health()["active_orders"], 0)

    def test_cancel_lifecycle_and_errors(self):
        resting = self.place(quantity=5, price=100).order
        canceled = self.engine.cancel_order(resting.order_id)

        self.assertEqual(canceled.status, OrderStatus.CANCELED)
        self.assertEqual(canceled.remaining, 5)
        self.assertEqual(
            self.engine.get_order(resting.order_id).status, OrderStatus.CANCELED
        )
        self.assertEqual(self.engine.get_book("BTC-USD")["bids"], [])
        self.assertEqual(self.engine.health()["active_orders"], 0)

        with self.assertRaises(OrderNotCancelableError) as ctx:
            self.engine.cancel_order(resting.order_id)
        self.assertEqual(ctx.exception.status, OrderStatus.CANCELED)
        self.assertEqual(ctx.exception.order_id, resting.order_id)

        with self.assertRaises(OrderNotFoundError):
            self.engine.cancel_order("O99999999")
        with self.assertRaises(OrderNotFoundError):
            self.engine.get_order("O99999999")
        with self.assertRaises(OrderNotFoundError):
            self.engine.cancel_order(123)  # type: ignore[arg-type]

    def test_cancel_filled_order_conflicts(self):
        self.place(side=Side.SELL, quantity=3, price=101)
        filled = self.engine.place_order("BTC-USD", "buy", "limit", 3, 101)

        with self.assertRaises(OrderNotCancelableError) as ctx:
            self.engine.cancel_order(filled.order.order_id)
        self.assertEqual(ctx.exception.status, OrderStatus.FILLED)
        with self.assertRaises(OrderNotCancelableError) as ctx:
            self.engine.cancel_order("O00000001")
        self.assertEqual(ctx.exception.status, OrderStatus.FILLED)

    def test_cancel_with_symbol_filter(self):
        self.place(symbol="ETH-USD", quantity=2, price=200)

        with self.assertRaises(OrderNotFoundError):
            self.engine.cancel_order("O00000001", symbol="BTC-USD")
        with self.assertRaises(UnknownSymbolError):
            self.engine.cancel_order("O00000001", symbol="DOGE-USD")

        canceled = self.engine.cancel_order("O00000001", symbol="ETH-USD")
        self.assertEqual(canceled.status, OrderStatus.CANCELED)

    def test_order_lookup_after_fill_keeps_final_state(self):
        maker = self.place(side=Side.SELL, quantity=5, price=101).order
        taker = self.engine.place_order("BTC-USD", "buy", "limit", 3, 101).order

        stored_maker = self.engine.get_order(maker.order_id)
        self.assertEqual(stored_maker.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(stored_maker.filled_quantity, 3)
        self.assertEqual(stored_maker.remaining, 2)
        self.assertEqual(stored_maker.average_fill_price, 101)
        self.assertEqual(
            self.engine.get_order(taker.order_id).status, OrderStatus.FILLED
        )


class EngineTradeHistoryTests(unittest.TestCase):
    def setUp(self):
        self.engine = MatchingEngine(["BTC-USD", "ETH-USD"])

    def make_trade(self, symbol, price, quantity):
        self.engine.place_order(symbol, "sell", "limit", quantity, price)
        result = self.engine.place_order(symbol, "buy", "market", quantity)
        self.assertEqual(len(result.trades), 1)
        return result.trades[0]

    def test_recent_trades_are_chronological_and_filterable(self):
        first = self.make_trade("BTC-USD", 100, 2)
        second = self.make_trade("ETH-USD", 200, 3)
        third = self.make_trade("ETH-USD", 201, 1)

        self.assertEqual(
            [t.trade_id for t in self.engine.recent_trades()],
            ["T00000001", "T00000002", "T00000003"],
        )
        self.assertEqual(self.engine.recent_trades("BTC-USD"), [first])
        self.assertEqual(self.engine.recent_trades("ETH-USD"), [second, third])
        self.assertEqual(self.engine.recent_trades("ETH-USD", limit=1), [third])
        self.assertEqual(self.engine.recent_trades(limit=2), [second, third])
        self.assertEqual(
            self.engine.recent_trades(symbol=" btc-usd ", limit=5), [first]
        )

    def test_recent_trades_validates_arguments(self):
        with self.assertRaises(UnknownSymbolError):
            self.engine.recent_trades("DOGE-USD")
        for limit in (0, -1, 1001, True, 1.5, "5"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.engine.recent_trades(limit=limit)

    def test_trade_history_is_bounded_but_total_is_lifetime(self):
        engine = MatchingEngine(["TEST"], max_trade_history=2)
        for price in (100, 101, 102):
            engine.place_order("TEST", "sell", "limit", 1, price)
            engine.place_order("TEST", "buy", "market", 1)
        self.assertEqual(
            [t.trade_id for t in engine.recent_trades()],
            ["T00000002", "T00000003"],
        )
        self.assertEqual(engine.health()["trades_total"], 3)

    def test_health_counts_active_orders(self):
        self.engine.place_order("BTC-USD", "sell", "limit", 5, 100)
        self.engine.place_order("BTC-USD", "buy", "limit", 3, 100)
        self.engine.place_order("BTC-USD", "buy", "limit", 2, 100)
        self.engine.place_order("BTC-USD", "buy", "limit", 4, 90)
        self.engine.place_order("ETH-USD", "sell", "limit", 1, 200)

        self.assertEqual(
            self.engine.health(),
            {
                "status": "ok",
                "symbols": ["BTC-USD", "ETH-USD"],
                "active_orders": 2,
                "orders_total": 5,
                "trades_total": 2,
            },
        )

    def test_get_book_validates_depth_and_symbol(self):
        for index, price in enumerate((100, 99, 98)):
            self.engine.place_order("BTC-USD", "buy", "limit", index + 1, price)

        self.assertEqual(len(self.engine.get_book("BTC-USD", depth=1)["bids"]), 1)
        self.assertEqual(len(self.engine.get_book("BTC-USD", depth=3)["bids"]), 3)
        for depth in (0, -1, 101, True, 1.5, "1"):
            with self.subTest(depth=depth), self.assertRaises(ValueError):
                self.engine.get_book("BTC-USD", depth=depth)
        with self.assertRaises(UnknownSymbolError):
            self.engine.get_book("DOGE-USD")
        with self.assertRaises(UnknownSymbolError):
            self.engine.get_book(123)  # type: ignore[arg-type]


class EngineConcurrencyTests(unittest.TestCase):
    def test_concurrent_crossing_orders_conserve_everything(self):
        engine = MatchingEngine(["TEST"])
        total_pairs = 100
        start = threading.Barrier(8)

        def submit(index):
            start.wait(timeout=5)
            side = "buy" if index % 2 == 0 else "sell"
            return engine.place_order("TEST", side, "limit", 1, 100)

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(submit, i) for i in range(total_pairs * 2)]
            results = [future.result(timeout=10) for future in futures]

        trades = [trade for result in results for trade in result.trades]
        self.assertEqual(len(trades), total_pairs)
        self.assertEqual(len({trade.trade_id for trade in trades}), total_pairs)
        self.assertEqual(
            sorted(trade.trade_id for trade in trades),
            [f"T{i:08d}" for i in range(1, total_pairs + 1)],
        )
        # PlacementResult.order is a snapshot from submission time: early
        # orders rested as NEW and were filled later as makers, so the final
        # state has to be read back from the engine.
        self.assertTrue(
            all(
                engine.get_order(result.order.order_id).status is OrderStatus.FILLED
                for result in results
            )
        )
        self.assertEqual(
            sorted(result.order.order_id for result in results),
            [f"O{i:08d}" for i in range(1, total_pairs * 2 + 1)],
        )
        self.assertEqual(engine.get_book("TEST")["bids"], [])
        self.assertEqual(engine.get_book("TEST")["asks"], [])
        self.assertEqual(
            engine.health(),
            {
                "status": "ok",
                "symbols": ["TEST"],
                "active_orders": 0,
                "orders_total": total_pairs * 2,
                "trades_total": total_pairs,
            },
        )
        self.assertEqual(sum(trade.quantity for trade in trades), total_pairs)

        # Every execution is attributed to the submitting taker, at one unit.
        for result in results:
            for trade in result.trades:
                self.assertEqual(trade.price, 100)
                self.assertEqual(trade.quantity, 1)
                self.assertEqual(trade.taker_order_id, result.order.order_id)
                self.assertNotEqual(trade.maker_order_id, trade.taker_order_id)


if __name__ == "__main__":
    unittest.main()
