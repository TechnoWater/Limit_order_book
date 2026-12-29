# Limit Order Book & Trading Engine

A small, dependency-free **limit order book and matching engine** in Python, wrapped in a threaded HTTP server with a built-in browser dashboard.

It is designed to be read end to end: the matching rules live in a single class, the data structures are plain Python, and every layer (engine, REST API, CLI, dashboard) can be run locally with no API keys, no database, and no third-party packages.

![LOB Engine dashboard](docs/dashboard.jpg)

## Highlights

- **Price-time priority matching** — best price first, FIFO within each price level.
- **Limit and market orders** — aggressive limits sweep multiple levels and rest any remainder; market orders never rest.
- **Multi-symbol engine** — one isolated order book per symbol behind a single lock.
- **Thread-safe by construction** — every public engine method is synchronized and returns detached snapshots.
- **HTTP/JSON API** — submit, inspect, and cancel orders; read the book, trades, and health.
- **Built-in dashboard** — a dark, responsive single-page UI with an order ticket, live depth bars, and a trade tape. No frontend build step or CDN.
- **Zero runtime dependencies** — Python standard library only; requires Python 3.9+.
- **Tested end to end** — 73 unit, API, and concurrency tests, with CI targeting Python 3.9 through 3.14.

## Quickstart

```bash
git clone https://github.com/<your-username>/limit-order-book.git
cd limit-order-book

python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Then try the entry points:

```bash
lob demo                                  # deterministic 7-step matching walkthrough
lob serve                                 # API + dashboard at http://127.0.0.1:8000
python -m unittest discover -s tests -v   # 73 tests
```

Or use the `Makefile`, which does not require installing the package:

```bash
make demo
make serve                       # http://127.0.0.1:8000
make serve PORT=9000 SYMBOLS=BTC-USD,ETH-USD
make test
```

> The dashboard lets you click **Load sample book**, place buy/sell limit or market orders, watch fills appear in the trade tape, and cancel your last resting order.

## Demo

`lob demo` runs a scripted walkthrough: it seeds five resting orders, sweeps two ask levels with an aggressive limit buy, rests a passive sell, partially fills a crossing buy, sweeps the bid side with a market sell, and cancels a resting order.

```text
LOB Engine demo  |  symbol BTC-USD  |  prices are integer ticks
Level format: price x quantity (resting orders)

1) Seed a two-sided book with five resting limit orders
  O00000001: SELL  5 @ 10100  -> new
  O00000002: SELL  7 @ 10120  -> new
  O00000003: SELL  4 @ 10150  -> new
  O00000004: BUY   6 @ 9900  -> new
  O00000005: BUY  10 @ 9850  -> new
  Book:
    asks  10100 x 5 (1)   10120 x 7 (1)   10150 x 4 (1)
    bids  9900 x 6 (1)   9850 x 10 (1)
    best bid 9900  |  best ask 10100  |  spread 200

2) Aggressive limit buy: 8 @ 10120 (sweeps two ask levels)
  O00000006: filled (filled 8/8, avg price 10107.50)
    T00000001: 5 @ 10100  maker=O00000001  taker=O00000006  aggressor=buy
    T00000002: 3 @ 10120  maker=O00000002  taker=O00000006  aggressor=buy

...

7) Cancel resting buy O00000005 (10 @ 9850)
  O00000005: canceled (10 unfilled)
  Final book:
    asks  10120 x 1 (1)   10150 x 4 (1)
    bids  9900 x 5 (1)
    best bid 9900  |  best ask 10120  |  spread 220

Trade tape (6 executions, oldest first)
  T00000001:  5 @ 10100 aggressor=buy  maker=O00000001  taker=O00000006
  ...
  T00000006:  1 @ 9900  aggressor=sell maker=O00000004  taker=O00000010
```

## How it works

```text
 Browser dashboard / curl / any HTTP client
                    │  JSON over HTTP
                    ▼
        TradingEngineServer  (ThreadingHTTPServer)
                    │  one MatchingEngine per server
                    ▼
             MatchingEngine  (one RLock)
          ┌─────────┼─────────┐
          ▼         ▼         ▼
   OrderBook(BTC-USD)  OrderBook(ETH-USD)  ...
          │
          ├─ bids: price → PriceLevel (FIFO deque of orders + total quantity)
          ├─ asks: price → PriceLevel (FIFO deque of orders + total quantity)
          └─ prices: sorted list of active price levels per side
```

### Matching rules

| Rule | Behaviour |
| --- | --- |
| Prices | Positive integers called **ticks** (for example cents). No floating point in the matching path. |
| Quantities | Positive integers. |
| Priority | Best price first; at the same price, oldest order first (FIFO). |
| Incoming limit | Matches the opposite side while the best opposite price crosses its limit. Each fill executes at the **resting maker's price**, which is at or better than the limit. Any unfilled remainder rests on its own side at its limit price. |
| Incoming market | Matches the opposite side at the best available prices until filled or liquidity runs out. Market orders never rest; any unfilled remainder is canceled. With no liquidity, the order is accepted and immediately canceled. |
| Cancel | Only resting orders can be canceled. Canceling a filled or already-canceled order raises a conflict. |
| IDs | Sequential and deterministic: orders `O00000001…`, trades `T00000001…`. |

### Order statuses

| Status | Meaning |
| --- | --- |
| `new` | Resting on the book with no fills yet. |
| `partially_filled` | Some quantity has executed; the remainder is resting on the book. |
| `filled` | Fully executed (`remaining == 0`). |
| `canceled` | Removed on request, or an unfilled market remainder was discarded. A market order can be `canceled` with `filled_quantity > 0`; inspect `filled_quantity` and `remaining` to distinguish a partial sweep from a total miss. |

Rows in the book are aggregated by price: `quantity` is the sum of remaining quantities and `order_count` is the number of resting orders at that price.

## HTTP API

Start the server with `lob serve` (defaults: `127.0.0.1:8000`, symbol `BTC-USD`). All API responses are JSON. Request bodies must be JSON objects and are limited to 64 KiB.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/` | Built-in dashboard. |
| `GET` | `/api/v1/health` | Engine status, configured symbols, and order/trade counters. |
| `GET` | `/api/v1/book/{symbol}?depth=10` | Aggregated book snapshot, best prices, and spread. `depth` is 1–100. |
| `POST` | `/api/v1/orders` | Submit a limit or market order. Returns `201` with the final order state and every trade it generated. |
| `GET` | `/api/v1/orders/{order_id}` | Latest known state of any order (including filled and canceled ones). |
| `DELETE` | `/api/v1/orders/{order_id}` | Cancel a resting order. Optional `?symbol=…` must match the order's book. |
| `GET` | `/api/v1/trades?symbol=BTC-USD&limit=50` | Recent trades, oldest first. `symbol` is optional; `limit` is 1–1000. |

Symbols are case-insensitive and whitespace-trimmed. `GET` endpoints return the top **10** book levels by default; the trade log keeps the most recent **10,000** executions in memory.

### Place an order

Required fields: `symbol`, `side` (`buy` or `sell`), `type` (`limit` or `market`), and `quantity` (positive integer). `price` (positive integer) is required for limit orders and must be omitted or `null` for market orders. Unknown fields are rejected with `400` so typos do not silently change an order.

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/orders \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"BTC-USD","side":"sell","type":"limit","quantity":5,"price":10100}' \
  | python3 -m json.tool
```

```json
{
  "order": {
    "order_id": "O00000001",
    "symbol": "BTC-USD",
    "side": "sell",
    "type": "limit",
    "price": 10100,
    "quantity": 5,
    "remaining": 5,
    "filled_quantity": 0,
    "status": "new",
    "average_fill_price": null
  },
  "trades": []
}
```

Now cross it with a smaller buy:

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/orders \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"BTC-USD","side":"buy","type":"limit","quantity":3,"price":10100}' \
  | python3 -m json.tool
```

```json
{
  "order": {
    "order_id": "O00000002",
    "symbol": "BTC-USD",
    "side": "buy",
    "type": "limit",
    "price": 10100,
    "quantity": 3,
    "remaining": 0,
    "filled_quantity": 3,
    "status": "filled",
    "average_fill_price": 10100.0
  },
  "trades": [
    {
      "trade_id": "T00000001",
      "symbol": "BTC-USD",
      "price": 10100,
      "quantity": 3,
      "maker_order_id": "O00000001",
      "taker_order_id": "O00000002",
      "aggressor_side": "buy"
    }
  ]
}
```

Inspect the book, then cancel the seller's remaining 2 units:

```bash
curl -s http://127.0.0.1:8000/api/v1/book/BTC-USD | python3 -m json.tool
curl -s -X DELETE http://127.0.0.1:8000/api/v1/orders/O00000001 | python3 -m json.tool
```

```json
{
  "symbol": "BTC-USD",
  "bids": [],
  "asks": [
    { "price": 10100, "quantity": 2, "order_count": 1 }
  ],
  "best_bid": null,
  "best_ask": 10100,
  "spread": null
}
```

A market order with no available liquidity returns `201` with `status: "canceled"` and no trades. A partially filled market order behaves the same way, with `filled_quantity` set to the amount that executed.

Book snapshots look like:

```json
{
  "symbol": "BTC-USD",
  "bids": [{ "price": 9900, "quantity": 6, "order_count": 1 }],
  "asks": [{ "price": 10100, "quantity": 5, "order_count": 1 }],
  "best_bid": 9900,
  "best_ask": 10100,
  "spread": 200
}
```

### Errors

```json
{
  "error": {
    "code": "order_not_cancelable",
    "message": "order 'O00000001' cannot be canceled because its status is 'filled'"
  }
}
```

| HTTP status | `error.code` | When |
| --- | --- | --- |
| `400` | `invalid_json` | Body is missing, empty, not UTF-8, or not valid JSON. |
| `400` | `invalid_request` | Body is not an object, required fields are missing, unknown fields are present, or a query parameter is invalid. |
| `400` | `invalid_order` | An order field fails validation (side, type, quantity, price, market price supplied, etc.). |
| `400` | `unknown_symbol` | The symbol is not configured on the server. |
| `404` | `not_found` | No such route. |
| `404` | `order_not_found` | The order id does not exist, or the optional symbol filter does not match. |
| `405` | `method_not_allowed` | A known route was called with the wrong HTTP method; the `Allow` header lists valid methods. |
| `409` | `order_not_cancelable` | The order is already filled or canceled. |
| `411` | `length_required` | `POST` request has no `Content-Length` header. |
| `413` | `payload_too_large` | Request body exceeds 64 KiB. |
| `500` | `internal_error` | Unexpected server error (details are logged, not returned). |

Error responses close the HTTP connection. Successful responses support keep-alive.

## Python API

The matching engine and order book can be used directly without the HTTP server:

```python
from lob import MatchingEngine

engine = MatchingEngine(["BTC-USD", "ETH-USD"])

engine.place_order("BTC-USD", "sell", "limit", quantity=5, price=10100)
result = engine.place_order("BTC-USD", "buy", "limit", quantity=3, price=10100)

print(result.order.status.value)         # filled
print(result.order.average_fill_price)   # 10100.0
print(result.trades[0].to_dict())
print(engine.get_book("BTC-USD", depth=5))
print(engine.recent_trades("BTC-USD", limit=10))

resting = engine.place_order("BTC-USD", "buy", "limit", quantity=4, price=9900)
canceled = engine.cancel_order(resting.order.order_id)
print(canceled.status.value)             # canceled
```

A few details worth knowing:

- `engine.place_order(...)` returns a `PlacementResult(order, trades)`. `order` is a **detached snapshot at submission time**: a limit order that rests as `new` and is filled later as a maker will still be reported as `new` in that original result. Use `engine.get_order(order_id)` for its latest state.
- Canceling an order that is no longer resting raises `OrderNotCancelableError`; an unknown id raises `OrderNotFoundError`.
- `OrderBook` can also be used on its own for a single symbol (`book.add_order(order)`, `book.cancel_order(id)`, `book.snapshot(depth)`).
- Invalid direct-engine input raises typed exceptions: `InvalidOrderError`, `UnknownSymbolError`, `OrderNotFoundError`, `OrderNotCancelableError`.

## CLI reference

```text
lob demo
lob serve [--host 127.0.0.1] [--port 8000] [--symbols BTC-USD,ETH-USD] [--access-log]
lob --version
```

`--access-log` logs each HTTP request to stderr. Binding to `0.0.0.0` exposes the unauthenticated API and dashboard to your network; do not do that on an untrusted network.

## Configuration and state

- Everything is **in memory**. Restarting the process clears all orders, trades, and counters.
- Symbols are configured at startup with `--symbols` (comma-separated). The default is `BTC-USD`.
- Trade history keeps the latest 10,000 executions by default (`MatchingEngine(max_trade_history=...)`). Lifetime counts remain available in `health()`.
- The order history keeps every accepted order so filled and canceled orders can still be looked up by id.

## Tests

```bash
make test
# or, without installing:
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Lint and formatting use Ruff, which is the only development dependency:

```bash
pip install -e ".[dev]"
make lint
```

The 73 tests cover:

- order validation and model invariants;
- FIFO priority, multi-level sweeps, partial fills, maker-price execution, market-order cancellation, and canceling;
- multi-symbol isolation, ID assignment, detached snapshots, and trade-history limits;
- a concurrency test that races 200 orders across 8 threads and verifies quantity, order, and trade conservation;
- every HTTP endpoint, status and error code, query/payload limits, keep-alive, routing, and dashboard serving;
- the CLI demo, version flag, and invalid-port handling.

CI runs the full suite on Python 3.9, 3.10, 3.11, 3.12, 3.13, and 3.14, plus Ruff lint and format checks.

## Project layout

```text
src/lob/
  models.py          Order, Trade, PlacementResult, enums, validation
  errors.py          typed domain exceptions
  book.py            single-symbol OrderBook, PriceLevel, FIFO matching
  engine.py          thread-safe multi-symbol MatchingEngine
  server.py          threading HTTP server, REST routing, error mapping
  cli.py             `lob demo` and `lob serve`
  demo.py            scripted terminal walkthrough
  static/index.html  built-in dashboard (HTML + CSS + vanilla JS)
tests/
  test_book.py       order validation and single-book matching
  test_engine.py     multi-symbol behaviour, history, concurrency
  test_server.py     HTTP API and dashboard integration tests
  test_cli.py        CLI demo and argument handling
docs/dashboard.jpg   screenshot of the built-in dashboard
.github/workflows/ci.yml
pyproject.toml       packaging, `lob` entry point, Ruff configuration
Makefile             install / test / lint / demo / serve / clean
LICENSE              MIT
```

## Design notes and limitations

This is an educational matching engine, not a production exchange. The simplifications are deliberate:

- **Single process, coarse lock.** One `RLock` serializes all engine operations, and the HTTP server is threaded only to keep slow clients from blocking one another. Throughput is bounded by that lock.
- **Sorted lists for price levels.** Inserting a brand-new price level is O(n) in the number of distinct levels; matching itself is O(fills). A production book would use balanced trees or heaps with better worst-case insertion and cache behaviour.
- **No persistence or recovery.** There is no write-ahead log, snapshotting, replication, or crash recovery; a restart loses everything.
- **Limited order types.** Limit and market orders only. There is no IOC/FOK beyond market orders' implicit immediate-or-cancel behaviour, no stop/stop-limit, post-only, iceberg, hidden, or pegged orders, and no order modification (cancel and replace manually).
- **No market microstructure features.** No accounts, balances, positions, margin, short-selling checks, self-trade prevention, fees, rebates, circuit breakers, or auction mechanisms.
- **No production security.** No authentication, authorization, TLS, rate limiting, or input hardening beyond validation and a 64 KiB body cap. It is meant for `127.0.0.1`.
- **Polling, not streaming.** The dashboard polls once per second; there are no WebSocket/SSE feeds, FIX gateway, or binary market-data protocol.
- **Integer ticks only.** Prices like `10100` are ticks in the instrument's smallest unit. Fractional prices require choosing a finer tick size before submitting.
- **Unbounded order history.** Orders are kept forever for lookup; only the trade deque is bounded.

Natural next steps: snapshot/event-log persistence, SSE or WebSocket market data, IOC/FOK orders, a price-level heap or tree, per-order cancel tracking, and load benchmarks.

## License

[MIT](LICENSE)
