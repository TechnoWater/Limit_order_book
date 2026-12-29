"""End-to-end tests for the HTTP API and built-in dashboard."""

import http.client
import json
import threading
import unittest

from lob.engine import MatchingEngine
from lob.server import MAX_BODY_BYTES, create_server

_UNSET = object()


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = MatchingEngine(["BTC-USD", "ETH-USD"])
        self.server = create_server(
            host="127.0.0.1", port=0, engine=self.engine, access_log=False
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.assertFalse(self.thread.is_alive())

    def call(self, method, path, payload=_UNSET, raw_body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        request_headers = dict(headers or {})
        body = None
        if raw_body is not None:
            body = raw_body
        elif payload is not _UNSET:
            body = json.dumps(payload).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")

        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            data = response.read()
            response_headers = {
                name.lower(): value for name, value in response.getheaders()
            }
        finally:
            connection.close()

        content_type = response_headers.get("content-type", "")
        if data and "application/json" in content_type:
            parsed = json.loads(data.decode("utf-8"))
        else:
            parsed = data
        return response.status, response_headers, parsed

    def post_order(
        self,
        symbol="BTC-USD",
        side="buy",
        order_type="limit",
        quantity=1,
        price=None,
        **extra,
    ):
        payload = {
            "symbol": symbol,
            "side": side,
            "type": order_type,
            "quantity": quantity,
        }
        if price is not None:
            payload["price"] = price
        payload.update(extra)
        return self.call("POST", "/api/v1/orders", payload=payload)

    def assert_error(self, response, status, code):
        actual_status, _, data = response
        self.assertEqual(actual_status, status)
        self.assertIsInstance(data, dict)
        self.assertEqual(set(data.keys()), {"error"})
        self.assertEqual(set(data["error"].keys()), {"code", "message"})
        self.assertEqual(data["error"]["code"], code)
        self.assertIsInstance(data["error"]["message"], str)
        self.assertTrue(data["error"]["message"])
        return data["error"]

    def seed_trade(self, symbol, price, quantity):
        self.post_order(symbol, "sell", "limit", quantity, price)
        status, _, data = self.post_order(symbol, "buy", "market", quantity)
        self.assertEqual(status, 201)
        self.assertEqual(len(data["trades"]), 1)
        return data["trades"][0]


class DashboardAndHealthTests(ServerTestCase):
    def test_dashboard_html_is_served(self):
        status, headers, body = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertIsInstance(body, bytes)
        self.assertIn(b"LOB Engine", body)
        self.assertIn(b"Order Ticket", body)
        self.assertIn(b"Recent Trades", body)
        self.assertNotIn(b"http://", body.replace(b"http://www.w3.org", b""))
        self.assertNotIn(b"https://", body)

    def test_head_request_returns_headers_without_body(self):
        status, headers, body = self.call("HEAD", "/")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertGreater(int(headers["content-length"]), 5_000)

    def test_health_and_empty_symbols(self):
        status, _, data = self.call("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertEqual(
            data,
            {
                "status": "ok",
                "symbols": ["BTC-USD", "ETH-USD"],
                "active_orders": 0,
                "orders_total": 0,
                "trades_total": 0,
            },
        )

    def test_empty_book_shape(self):
        status, _, data = self.call("GET", "/api/v1/book/BTC-USD")
        self.assertEqual(status, 200)
        self.assertEqual(
            data,
            {
                "symbol": "BTC-USD",
                "bids": [],
                "asks": [],
                "best_bid": None,
                "best_ask": None,
                "spread": None,
            },
        )

    def test_create_server_defaults_and_custom_symbols(self):
        default_server = create_server(port=0)
        try:
            self.assertEqual(default_server.engine.symbols, ["BTC-USD"])
        finally:
            default_server.server_close()
        custom_server = create_server(port=0, symbols=["sol-usd", "AVAX-USD"])
        try:
            self.assertEqual(custom_server.engine.symbols, ["SOL-USD", "AVAX-USD"])
        finally:
            custom_server.server_close()


class OrderEndpointTests(ServerTestCase):
    def test_place_resting_limit_order_and_read_it_back(self):
        status, headers, data = self.post_order(side="sell", quantity=5, price=10100)
        self.assertEqual(status, 201)
        self.assertNotEqual(headers.get("connection"), "close")
        expected_order = {
            "order_id": "O00000001",
            "symbol": "BTC-USD",
            "side": "sell",
            "type": "limit",
            "price": 10100,
            "quantity": 5,
            "remaining": 5,
            "filled_quantity": 0,
            "status": "new",
            "average_fill_price": None,
        }
        self.assertEqual(data, {"order": expected_order, "trades": []})

        status, _, data = self.call("GET", "/api/v1/orders/O00000001")
        self.assertEqual(status, 200)
        self.assertEqual(data, {"order": expected_order})

        status, _, data = self.call("GET", "/api/v1/book/BTC-USD")
        self.assertEqual(status, 200)
        self.assertEqual(
            data["asks"], [{"price": 10100, "quantity": 5, "order_count": 1}]
        )
        self.assertEqual(data["bids"], [])
        self.assertEqual(data["best_ask"], 10100)
        self.assertIsNone(data["best_bid"])
        self.assertIsNone(data["spread"])

        status, _, data = self.call("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertEqual(data["active_orders"], 1)
        self.assertEqual(data["orders_total"], 1)

    def test_crossing_limit_order_trades_and_updates_maker(self):
        self.post_order(side="sell", quantity=5, price=10100)
        status, _, data = self.post_order(side="buy", quantity=3, price=10100)

        self.assertEqual(status, 201)
        self.assertEqual(
            data["order"],
            {
                "order_id": "O00000002",
                "symbol": "BTC-USD",
                "side": "buy",
                "type": "limit",
                "price": 10100,
                "quantity": 3,
                "remaining": 0,
                "filled_quantity": 3,
                "status": "filled",
                "average_fill_price": 10100.0,
            },
        )
        trade = {
            "trade_id": "T00000001",
            "symbol": "BTC-USD",
            "price": 10100,
            "quantity": 3,
            "maker_order_id": "O00000001",
            "taker_order_id": "O00000002",
            "aggressor_side": "buy",
        }
        self.assertEqual(data["trades"], [trade])

        status, _, maker = self.call("GET", "/api/v1/orders/O00000001")
        self.assertEqual(status, 200)
        self.assertEqual(maker["order"]["status"], "partially_filled")
        self.assertEqual(maker["order"]["remaining"], 2)
        self.assertEqual(maker["order"]["filled_quantity"], 3)

        status, _, book = self.call("GET", "/api/v1/book/BTC-USD")
        self.assertEqual(status, 200)
        self.assertEqual(
            book["asks"], [{"price": 10100, "quantity": 2, "order_count": 1}]
        )
        self.assertEqual(book["bids"], [])
        self.assertEqual(book["best_ask"], 10100)

        status, _, trades = self.call("GET", "/api/v1/trades?symbol=BTC-USD")
        self.assertEqual(status, 200)
        self.assertEqual(trades, {"trades": [trade]})

    def test_aggressive_order_can_sweep_levels_and_rest(self):
        self.post_order(side="sell", quantity=2, price=100)
        self.post_order(side="sell", quantity=2, price=101)
        status, _, data = self.post_order(side="buy", quantity=5, price=101)

        self.assertEqual(status, 201)
        self.assertEqual(
            [(trade["price"], trade["quantity"]) for trade in data["trades"]],
            [(100, 2), (101, 2)],
        )
        self.assertEqual(data["order"]["status"], "partially_filled")
        self.assertEqual(data["order"]["remaining"], 1)
        self.assertEqual(data["order"]["filled_quantity"], 4)
        self.assertEqual(data["order"]["average_fill_price"], 100.5)

        status, _, book = self.call("GET", "/api/v1/book/BTC-USD")
        self.assertEqual(status, 200)
        self.assertEqual(book["asks"], [])
        self.assertEqual(
            book["bids"], [{"price": 101, "quantity": 1, "order_count": 1}]
        )

    def test_market_order_without_liquidity_is_canceled(self):
        status, _, data = self.post_order(side="buy", order_type="market", quantity=4)
        self.assertEqual(status, 201)
        self.assertEqual(data["trades"], [])
        self.assertEqual(
            data["order"],
            {
                "order_id": "O00000001",
                "symbol": "BTC-USD",
                "side": "buy",
                "type": "market",
                "price": None,
                "quantity": 4,
                "remaining": 4,
                "filled_quantity": 0,
                "status": "canceled",
                "average_fill_price": None,
            },
        )
        status, _, book = self.call("GET", "/api/v1/book/BTC-USD")
        self.assertEqual(book["bids"], [])
        self.assertEqual(book["asks"], [])

    def test_market_order_with_liquidity_fills_or_cancels_remainder(self):
        self.post_order(side="sell", quantity=3, price=100)
        status, _, data = self.post_order(side="buy", order_type="market", quantity=5)
        self.assertEqual(status, 201)
        self.assertEqual(len(data["trades"]), 1)
        self.assertEqual(data["order"]["status"], "canceled")
        self.assertEqual(data["order"]["filled_quantity"], 3)
        self.assertEqual(data["order"]["remaining"], 2)
        self.assertEqual(data["order"]["price"], None)

    def test_multi_symbol_requests_are_isolated(self):
        self.post_order(symbol="BTC-USD", side="buy", quantity=1, price=100)
        self.post_order(symbol="ETH-USD", side="sell", quantity=2, price=200)
        _, _, btc_book = self.call("GET", "/api/v1/book/BTC-USD")
        _, _, eth_book = self.call("GET", "/api/v1/book/ETH-USD")
        self.assertEqual(btc_book["best_bid"], 100)
        self.assertIsNone(btc_book["best_ask"])
        self.assertIsNone(eth_book["best_bid"])
        self.assertEqual(eth_book["best_ask"], 200)

    def test_symbol_input_is_case_and_whitespace_insensitive(self):
        status, _, data = self.post_order(
            symbol=" btc-usd ", side="buy", quantity=1, price=100
        )
        self.assertEqual(status, 201)
        self.assertEqual(data["order"]["symbol"], "BTC-USD")
        status, _, book = self.call("GET", "/api/v1/book/btc-usd")
        self.assertEqual(status, 200)
        self.assertEqual(book["symbol"], "BTC-USD")
        self.assertEqual(book["bids"][0]["price"], 100)

    def test_invalid_order_and_request_payloads(self):
        cases = [
            ("malformed json", b"{not json", 400, "invalid_json"),
            ("invalid utf8", b"\xff\xfe", 400, "invalid_json"),
            ("empty body", b"", 400, "invalid_json"),
            ("array body", b"[]", 400, "invalid_request"),
            ("scalar body", b"5", 400, "invalid_request"),
            (
                "missing quantity",
                json.dumps(
                    {"symbol": "BTC-USD", "side": "buy", "type": "limit", "price": 100}
                ).encode(),
                400,
                "invalid_request",
            ),
            (
                "unknown field",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": "buy",
                        "type": "limit",
                        "quantity": 1,
                        "price": 100,
                        "client_id": "x",
                    }
                ).encode(),
                400,
                "invalid_request",
            ),
            (
                "unknown symbol",
                json.dumps(
                    {
                        "symbol": "DOGE-USD",
                        "side": "buy",
                        "type": "limit",
                        "quantity": 1,
                        "price": 100,
                    }
                ).encode(),
                400,
                "unknown_symbol",
            ),
            (
                "invalid side",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": "hold",
                        "type": "limit",
                        "quantity": 1,
                        "price": 100,
                    }
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "non-string side",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": ["buy"],
                        "type": "limit",
                        "quantity": 1,
                        "price": 100,
                    }
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "invalid type",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": "buy",
                        "type": "stop",
                        "quantity": 1,
                        "price": 100,
                    }
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "zero quantity",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": "buy",
                        "type": "limit",
                        "quantity": 0,
                        "price": 100,
                    }
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "string quantity",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": "buy",
                        "type": "limit",
                        "quantity": "1",
                        "price": 100,
                    }
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "bool quantity",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": "buy",
                        "type": "limit",
                        "quantity": True,
                        "price": 100,
                    }
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "float quantity",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": "buy",
                        "type": "limit",
                        "quantity": 1.5,
                        "price": 100,
                    }
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "limit missing price",
                json.dumps(
                    {"symbol": "BTC-USD", "side": "buy", "type": "limit", "quantity": 1}
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "limit null price",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": "buy",
                        "type": "limit",
                        "quantity": 1,
                        "price": None,
                    }
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "limit zero price",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": "buy",
                        "type": "limit",
                        "quantity": 1,
                        "price": 0,
                    }
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "market with price",
                json.dumps(
                    {
                        "symbol": "BTC-USD",
                        "side": "buy",
                        "type": "market",
                        "quantity": 1,
                        "price": 100,
                    }
                ).encode(),
                400,
                "invalid_order",
            ),
            (
                "non-string symbol",
                json.dumps(
                    {
                        "symbol": 123,
                        "side": "buy",
                        "type": "limit",
                        "quantity": 1,
                        "price": 100,
                    }
                ).encode(),
                400,
                "unknown_symbol",
            ),
        ]

        for name, raw, expected_status, expected_code in cases:
            with self.subTest(case=name):
                status, headers, data = self.call(
                    "POST",
                    "/api/v1/orders",
                    raw_body=raw,
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(status, expected_status)
                self.assertEqual(data["error"]["code"], expected_code)
                self.assertTrue(data["error"]["message"])
                self.assertEqual(headers.get("connection"), "close")

        # None of the rejected requests may have mutated the engine.
        _, _, health = self.call("GET", "/api/v1/health")
        self.assertEqual(health["orders_total"], 0)
        self.assertEqual(health["active_orders"], 0)
        _, _, book = self.call("GET", "/api/v1/book/BTC-USD")
        self.assertEqual(book["bids"], [])
        self.assertEqual(book["asks"], [])

    def test_market_order_with_null_price_is_accepted(self):
        status, _, data = self.post_order(
            side="buy", order_type="market", quantity=2, price=None
        )
        # price=None is omitted by the helper, so send an explicit null instead.
        self.assertEqual(status, 201)
        self.assertEqual(data["order"]["type"], "market")
        status, _, data = self.call(
            "POST",
            "/api/v1/orders",
            payload={
                "symbol": "BTC-USD",
                "side": "sell",
                "type": "market",
                "quantity": 1,
                "price": None,
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(data["order"]["status"], "canceled")

    def test_missing_content_length_is_rejected(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.putrequest("POST", "/api/v1/orders")
            connection.endheaders()
            response = connection.getresponse()
            data = json.loads(response.read().decode("utf-8"))
            self.assertEqual(response.status, 411)
            self.assertEqual(data["error"]["code"], "length_required")
            self.assertEqual(response.getheader("Connection"), "close")
        finally:
            connection.close()

    def test_oversized_body_is_rejected(self):
        body = b'{"symbol":"' + b"x" * MAX_BODY_BYTES + b'"}'
        status, headers, data = self.call(
            "POST",
            "/api/v1/orders",
            raw_body=body,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 413)
        self.assertEqual(data["error"]["code"], "payload_too_large")
        self.assertEqual(headers.get("connection"), "close")


class CancelEndpointTests(ServerTestCase):
    def test_cancel_resting_order_then_conflict(self):
        self.post_order(side="sell", quantity=5, price=10100)

        status, _, data = self.call("DELETE", "/api/v1/orders/O00000001")
        self.assertEqual(status, 200)
        self.assertEqual(data["order"]["status"], "canceled")
        self.assertEqual(data["order"]["remaining"], 5)
        self.assertEqual(data["order"]["filled_quantity"], 0)

        status, _, data = self.call("GET", "/api/v1/orders/O00000001")
        self.assertEqual(status, 200)
        self.assertEqual(data["order"]["status"], "canceled")

        status, _, data = self.call("GET", "/api/v1/book/BTC-USD")
        self.assertEqual(data["asks"], [])
        self.assertEqual(data["bids"], [])

        error = self.assert_error(
            self.call("DELETE", "/api/v1/orders/O00000001"),
            409,
            "order_not_cancelable",
        )
        self.assertIn("canceled", error["message"])

        self.assert_error(
            self.call("DELETE", "/api/v1/orders/O99999999"),
            404,
            "order_not_found",
        )
        self.assert_error(
            self.call("GET", "/api/v1/orders/O99999999"),
            404,
            "order_not_found",
        )

    def test_cancel_filled_order_is_a_conflict(self):
        self.post_order(side="sell", quantity=2, price=10200)
        self.post_order(side="buy", quantity=2, price=10200)
        error = self.assert_error(
            self.call("DELETE", "/api/v1/orders/O00000001"),
            409,
            "order_not_cancelable",
        )
        self.assertIn("filled", error["message"])

    def test_cancel_with_symbol_filter(self):
        self.post_order(symbol="ETH-USD", side="sell", quantity=1, price=2000)

        self.assert_error(
            self.call("DELETE", "/api/v1/orders/O00000001?symbol=BTC-USD"),
            404,
            "order_not_found",
        )
        self.assert_error(
            self.call("DELETE", "/api/v1/orders/O00000001?symbol=DOGE-USD"),
            400,
            "unknown_symbol",
        )

        status, _, data = self.call("DELETE", "/api/v1/orders/O00000001?symbol=eth-usd")
        self.assertEqual(status, 200)
        self.assertEqual(data["order"]["status"], "canceled")
        self.assertEqual(data["order"]["symbol"], "ETH-USD")


class QueryAndRoutingTests(ServerTestCase):
    def test_book_query_validation_and_depth(self):
        for index, price in enumerate((100, 99, 98)):
            self.post_order(side="buy", quantity=index + 1, price=price)

        status, _, data = self.call("GET", "/api/v1/book/BTC-USD?depth=2")
        self.assertEqual(status, 200)
        self.assertEqual([level["price"] for level in data["bids"]], [100, 99])

        for query in (
            "depth=0",
            "depth=101",
            "depth=-1",
            "depth=abc",
            "depth=1.5",
            "depth=",
        ):
            with self.subTest(query=query):
                self.assert_error(
                    self.call("GET", f"/api/v1/book/BTC-USD?{query}"),
                    400,
                    "invalid_request",
                )

    def test_trades_filter_limit_and_validation(self):
        first = self.seed_trade("BTC-USD", 100, 1)
        second = self.seed_trade("ETH-USD", 200, 2)
        third = self.seed_trade("ETH-USD", 201, 1)

        status, _, data = self.call("GET", "/api/v1/trades")
        self.assertEqual(status, 200)
        self.assertEqual(data["trades"], [first, second, third])

        status, _, data = self.call("GET", "/api/v1/trades?symbol=BTC-USD")
        self.assertEqual(status, 200)
        self.assertEqual(data["trades"], [first])

        status, _, data = self.call("GET", "/api/v1/trades?symbol=ETH-USD&limit=1")
        self.assertEqual(status, 200)
        self.assertEqual(data["trades"], [third])

        status, _, data = self.call("GET", "/api/v1/trades?limit=2")
        self.assertEqual(status, 200)
        self.assertEqual(data["trades"], [second, third])

        for query in ("limit=0", "limit=1001", "limit=abc", "limit=", "symbol="):
            with self.subTest(query=query):
                self.assert_error(
                    self.call("GET", f"/api/v1/trades?{query}"),
                    400,
                    "unknown_symbol" if query == "symbol=" else "invalid_request",
                )

    def test_unknown_symbol_paths(self):
        self.assert_error(
            self.call("GET", "/api/v1/book/DOGE-USD"), 400, "unknown_symbol"
        )
        self.assert_error(
            self.call("GET", "/api/v1/trades?symbol=DOGE-USD"), 400, "unknown_symbol"
        )

    def test_unknown_routes_and_method_not_allowed(self):
        self.assert_error(self.call("GET", "/nope"), 404, "not_found")
        self.assert_error(self.call("GET", "/api/v1/book"), 404, "not_found")
        self.assert_error(
            self.call("GET", "/api/v1/orders/O00000001/extra"), 404, "not_found"
        )
        self.assert_error(
            self.call("POST", "/api/v1/nope", payload={}), 404, "not_found"
        )

        cases = [
            ("POST", "/", {}, "GET"),
            ("POST", "/api/v1/book/BTC-USD", {}, "GET"),
            ("GET", "/api/v1/orders", _UNSET, "POST"),
            ("PUT", "/api/v1/orders", {}, "POST"),
            ("DELETE", "/api/v1/book/BTC-USD", _UNSET, "GET"),
            ("DELETE", "/api/v1/trades", _UNSET, "GET"),
            ("PATCH", "/api/v1/orders/O00000001", {}, "GET, DELETE"),
            ("OPTIONS", "/api/v1/health", _UNSET, "GET"),
        ]
        for method, path, payload, allow in cases:
            with self.subTest(method=method, path=path):
                status, headers, data = self.call(method, path, payload=payload)
                self.assertEqual(status, 405)
                self.assertEqual(headers.get("allow"), allow)
                self.assertEqual(data["error"]["code"], "method_not_allowed")

    def test_keep_alive_serves_multiple_requests_on_one_connection(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            for _ in range(2):
                connection.request("GET", "/api/v1/health")
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())["status"], "ok")

            body = json.dumps(
                {
                    "symbol": "BTC-USD",
                    "side": "buy",
                    "type": "limit",
                    "quantity": 2,
                    "price": 100,
                }
            ).encode("utf-8")
            connection.request(
                "POST",
                "/api/v1/orders",
                body=body,
                headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 201)
            created = json.loads(response.read())
            self.assertEqual(created["order"]["order_id"], "O00000001")

            connection.request("GET", "/api/v1/book/BTC-USD")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            book = json.loads(response.read())
            self.assertEqual(book["bids"][0]["quantity"], 2)
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
