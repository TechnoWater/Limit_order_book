"""Zero-dependency HTTP/JSON server and built-in dashboard for the engine."""

from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from .engine import MAX_BOOK_DEPTH, MAX_TRADES_LIMIT, MatchingEngine
from .errors import (
    InvalidOrderError,
    OrderNotCancelableError,
    OrderNotFoundError,
    UnknownSymbolError,
)

logger = logging.getLogger("lob.server")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
MAX_BODY_BYTES = 64 * 1024
DEFAULT_TRADES_LIMIT = 50

_UI_FILE = Path(__file__).with_name("static") / "index.html"


class ApiError(Exception):
    """An error that maps directly to an HTTP status and JSON error body."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


class TradingEngineServer(ThreadingHTTPServer):
    """Threaded HTTP server that exposes one :class:`MatchingEngine`."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: Tuple[str, int],
        engine: MatchingEngine,
        access_log: bool = False,
    ) -> None:
        self.engine = engine
        self.access_log = access_log
        self.ui_html = _UI_FILE.read_bytes()
        super().__init__(address, TradingRequestHandler)


class TradingRequestHandler(BaseHTTPRequestHandler):
    """Routes REST calls to the matching engine and serves the dashboard."""

    protocol_version = "HTTP/1.1"
    server_version = "LobEngine/0.1"
    sys_version = ""

    # ------------------------------------------------------------------
    # HTTP method entry points
    # ------------------------------------------------------------------
    def do_GET(self) -> None:
        self._handle(self._route_get)

    def do_POST(self) -> None:
        self._handle(self._route_post)

    def do_DELETE(self) -> None:
        self._handle(self._route_delete)

    def do_PUT(self) -> None:
        self._handle(self._route_unsupported)

    def do_PATCH(self) -> None:
        self._handle(self._route_unsupported)

    def do_OPTIONS(self) -> None:
        self._handle(self._route_unsupported)

    def do_HEAD(self) -> None:
        self._handle(self._route_get)

    # ------------------------------------------------------------------
    # Request plumbing
    # ------------------------------------------------------------------
    def _handle(self, action: Any) -> None:
        try:
            action()
        except ApiError as exc:
            self._send_error_json(exc.status, exc.code, exc.message, exc.headers)
        except UnknownSymbolError as exc:
            self._send_error_json(400, "unknown_symbol", str(exc))
        except InvalidOrderError as exc:
            self._send_error_json(400, "invalid_order", str(exc))
        except OrderNotFoundError as exc:
            self._send_error_json(404, "order_not_found", str(exc))
        except OrderNotCancelableError as exc:
            self._send_error_json(409, "order_not_cancelable", str(exc))
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:  # pragma: no cover - defensive last resort
            logger.exception(
                "Unhandled error while processing %s %s", self.command, self.path
            )
            try:
                self._send_error_json(
                    500, "internal_error", "an unexpected server error occurred"
                )
            except OSError:
                self.close_connection = True

    def _route(self) -> Tuple[List[str], Dict[str, List[str]]]:
        parsed = urlsplit(self.path)
        if parsed.path == "/":
            segments: List[str] = []
        else:
            segments = [unquote(part) for part in parsed.path.strip("/").split("/")]
        query = parse_qs(parsed.query, keep_blank_values=True)
        return segments, query

    def _route_get(self) -> None:
        segments, query = self._route()
        engine: MatchingEngine = self.server.engine  # type: ignore[attr-defined]

        if segments == []:
            self._send_bytes(
                200,
                self.server.ui_html,  # type: ignore[attr-defined]
                "text/html; charset=utf-8",
            )
        elif segments == ["api", "v1", "health"]:
            self._send_json(200, engine.health())
        elif segments == ["api", "v1", "trades"]:
            self._get_trades(engine, query)
        elif len(segments) == 4 and segments[:3] == ["api", "v1", "book"]:
            self._get_book(engine, segments[3], query)
        elif len(segments) == 4 and segments[:3] == ["api", "v1", "orders"]:
            self._send_json(200, {"order": engine.get_order(segments[3]).to_dict()})
        else:
            self._not_found(segments)

    def _route_post(self) -> None:
        segments, _ = self._route()
        engine: MatchingEngine = self.server.engine  # type: ignore[attr-defined]

        if segments == ["api", "v1", "orders"]:
            data = self._read_json_object()
            missing = sorted({"symbol", "side", "type", "quantity"} - set(data.keys()))
            if missing:
                raise ApiError(
                    400,
                    "invalid_request",
                    "missing required field(s): " + ", ".join(missing),
                )
            unknown = sorted(
                set(data.keys()) - {"symbol", "side", "type", "quantity", "price"}
            )
            if unknown:
                raise ApiError(
                    400,
                    "invalid_request",
                    "unknown field(s): " + ", ".join(unknown),
                )

            result = engine.place_order(
                symbol=data["symbol"],
                side=data["side"],
                order_type=data["type"],
                quantity=data["quantity"],
                price=data.get("price"),
            )
            self._send_json(201, result.to_dict())
        else:
            self._not_found(segments)

    def _route_delete(self) -> None:
        segments, query = self._route()
        engine: MatchingEngine = self.server.engine  # type: ignore[attr-defined]

        if len(segments) == 4 and segments[:3] == ["api", "v1", "orders"]:
            order = engine.cancel_order(
                segments[3], symbol=self._optional_query(query, "symbol")
            )
            self._send_json(200, {"order": order.to_dict()})
        else:
            self._not_found(segments)

    def _route_unsupported(self) -> None:
        segments, _ = self._route()
        self._not_found(segments)

    def _not_found(self, segments: List[str]) -> None:
        allowed = self._allowed_methods(segments)
        if allowed is not None:
            raise ApiError(
                405,
                "method_not_allowed",
                f"method {self.command} is not allowed for this resource",
                headers={"Allow": allowed},
            )
        path = urlsplit(self.path).path
        raise ApiError(404, "not_found", f"no route for {self.command} {path}")

    @staticmethod
    def _allowed_methods(segments: List[str]) -> Optional[str]:
        if segments == []:
            return "GET"
        if segments == ["api", "v1", "orders"]:
            return "POST"
        if segments in (["api", "v1", "health"], ["api", "v1", "trades"]):
            return "GET"
        if len(segments) == 4 and segments[:3] == ["api", "v1", "book"]:
            return "GET"
        if len(segments) == 4 and segments[:3] == ["api", "v1", "orders"]:
            return "GET, DELETE"
        return None

    # ------------------------------------------------------------------
    # Endpoint helpers
    # ------------------------------------------------------------------
    def _get_book(
        self, engine: MatchingEngine, symbol: str, query: Dict[str, List[str]]
    ) -> None:
        depth = self._int_query(
            query, "depth", default=10, minimum=1, maximum=MAX_BOOK_DEPTH
        )
        self._send_json(200, engine.get_book(symbol, depth=depth))

    def _get_trades(self, engine: MatchingEngine, query: Dict[str, List[str]]) -> None:
        limit = self._int_query(
            query,
            "limit",
            default=DEFAULT_TRADES_LIMIT,
            minimum=1,
            maximum=MAX_TRADES_LIMIT,
        )
        trades = engine.recent_trades(
            symbol=self._optional_query(query, "symbol"), limit=limit
        )
        self._send_json(200, {"trades": [trade.to_dict() for trade in trades]})

    @staticmethod
    def _optional_query(query: Dict[str, List[str]], name: str) -> Optional[str]:
        values = query.get(name)
        return values[0] if values else None

    @staticmethod
    def _int_query(
        query: Dict[str, List[str]],
        name: str,
        default: int,
        minimum: int,
        maximum: int,
    ) -> int:
        values = query.get(name)
        if values is None:
            return default
        raw = values[0]
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ApiError(
                400, "invalid_request", f"query parameter {name!r} must be an integer"
            ) from None
        if value < minimum or value > maximum:
            raise ApiError(
                400,
                "invalid_request",
                f"query parameter {name!r} must be between {minimum} and {maximum}",
            )
        return value

    def _read_json_object(self) -> Dict[str, Any]:
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            raise ApiError(411, "length_required", "Content-Length header is required")
        try:
            length = int(length_header)
        except ValueError:
            raise ApiError(
                400, "invalid_request", "Content-Length must be a non-negative integer"
            ) from None
        if length < 0:
            raise ApiError(
                400, "invalid_request", "Content-Length must be a non-negative integer"
            )
        if length > MAX_BODY_BYTES:
            raise ApiError(
                413,
                "payload_too_large",
                f"request body must be at most {MAX_BODY_BYTES} bytes",
            )
        if length == 0:
            raise ApiError(400, "invalid_json", "request body must be a JSON object")

        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ApiError(400, "invalid_request", "request body ended early")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(
                400, "invalid_json", "request body must be valid UTF-8 JSON"
            ) from None
        if not isinstance(data, dict):
            raise ApiError(400, "invalid_request", "request body must be a JSON object")
        return data

    # ------------------------------------------------------------------
    # Response helpers
    # ------------------------------------------------------------------
    def _send_json(
        self,
        status: int,
        payload: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
        self._send_bytes(status, body, "application/json; charset=utf-8", headers)

    def _send_error_json(
        self,
        status: int,
        code: str,
        message: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        # Error responses always close the connection so an unread request body
        # can never desynchronise a keep-alive stream.
        body = json.dumps(
            {"error": {"code": code, "message": message}},
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        self._send_bytes(
            status, body, "application/json; charset=utf-8", headers, close=True
        )

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        headers: Optional[Dict[str, str]] = None,
        close: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        if headers:
            for name, value in headers.items():
                self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "access_log", False):
            logger.info("%s - %s", self.address_string(), fmt % args)


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    engine: Optional[MatchingEngine] = None,
    symbols: Optional[Iterable[str]] = None,
    access_log: bool = False,
) -> TradingEngineServer:
    """Create a configured server. Call ``serve_forever()`` to start it."""
    if engine is None:
        engine = MatchingEngine(symbols if symbols is not None else ("BTC-USD",))
    return TradingEngineServer((host, port), engine, access_log=access_log)
