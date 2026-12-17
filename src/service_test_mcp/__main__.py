"""Entry point.

    service-test-mcp                         MCP server over stdio (what VS Code starts)
    service-test-mcp --transport http        MCP server over streamable HTTP (http://127.0.0.1:8765/mcp)
    service-test-mcp --demo-server           local demo SOAP + REST services (port 8899) to try it without real ones
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="service-test-mcp",
                                     description="MCP server: send requests to APIs and services, assert on responses")
    parser.add_argument("--version", action="version", version=f"service-test-mcp {__version__}")
    parser.add_argument("--transport", default="stdio", choices=("stdio", "http"),
                        help="stdio (VS Code) or http (streamable HTTP for other agents)")
    parser.add_argument("--host", default=os.environ.get("STM_HTTP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("STM_HTTP_PORT", "8765")))
    parser.add_argument("--demo-server", action="store_true", help="start the local demo services")
    parser.add_argument("--demo-port", type=int, default=8899)
    parser.add_argument("--log-level", default="WARNING", help="stderr log level (default WARNING)")
    args = parser.parse_args(argv)
    # stdout is the MCP channel - logs must go to stderr only.
    logging.basicConfig(stream=sys.stderr, level=args.log_level.upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.demo_server:
        from .demo import serve_forever

        serve_forever(args.demo_port)
        return 0
    if args.transport == "http":
        from .server import run_http

        run_http(args.host, args.port, os.environ.get("STM_HTTP_TOKEN") or None)
        return 0
    from .server import run_stdio

    run_stdio()
    return 0


if __name__ == "__main__":
    sys.exit(main())
