"""Command-line interface: ``lob demo`` and ``lob serve``."""

from __future__ import annotations

import argparse
import logging
import sys
from typing import List, Optional

from . import __version__
from .demo import run_demo
from .server import DEFAULT_HOST, DEFAULT_PORT, create_server


def _positive_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("port must be an integer") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lob",
        description="A simple limit order book, matching engine, and trading server.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser(
        "demo",
        help="run a scripted order-book walkthrough",
        description=(
            "Run a deterministic walkthrough of matching, resting, "
            "and canceling orders."
        ),
    )

    serve = subparsers.add_parser(
        "serve",
        help="start the HTTP API and browser dashboard",
        description="Start the trading engine HTTP server and built-in dashboard.",
    )
    serve.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"interface to bind (default: {DEFAULT_HOST})",
    )
    serve.add_argument(
        "--port",
        type=_positive_port,
        default=DEFAULT_PORT,
        help=f"port to listen on (default: {DEFAULT_PORT})",
    )
    serve.add_argument(
        "--symbols",
        default="BTC-USD",
        help="comma-separated symbols to list (default: BTC-USD)",
    )
    serve.add_argument(
        "--access-log",
        action="store_true",
        help="log every HTTP request to stderr",
    )
    return parser


def _run_serve(args: argparse.Namespace) -> int:
    symbols: List[str] = [
        part.strip() for part in args.symbols.split(",") if part.strip()
    ]
    if args.access_log:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    try:
        server = create_server(
            host=args.host,
            port=args.port,
            symbols=symbols,
            access_log=args.access_log,
        )
    except (ValueError, TypeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    bound_host, bound_port = server.server_address[:2]
    display_host = "127.0.0.1" if bound_host == "0.0.0.0" else bound_host
    base_url = f"http://{display_host}:{bound_port}"

    print(f"LOB Engine listening on {base_url}")
    print(f"Symbols: {', '.join(server.engine.symbols)}")
    print(f"Dashboard: {base_url}/")
    print("Press Ctrl+C to stop.", flush=True)

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        server.server_close()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "demo":
        run_demo()
        return 0
    if args.command == "serve":
        return _run_serve(args)
    return 2  # pragma: no cover - argparse enforces the choices


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
