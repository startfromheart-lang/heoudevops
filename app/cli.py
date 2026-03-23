"""Command line entry point for running the webhook deployment service."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from typing import Optional

# Set ProactorEventLoop for Windows to support subprocess operations
# This must be done BEFORE any event loop is created
if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

import uvicorn

DEFAULT_HOST = os.getenv("WEBHOOK_HOST", "0.0.0.0")
DEFAULT_PORT = int(os.getenv("WEBHOOK_PORT", "8000"))
DEFAULT_WORKERS = int(os.getenv("WEBHOOK_WORKERS", "1"))
DEFAULT_LOG_LEVEL = os.getenv("WEBHOOK_LOG_LEVEL", "info")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Secure webhook deployment service")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Host interface to bind (default: %(default)s)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port to listen on (default: %(default)s)")
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help="Number of worker processes (default: %(default)s)",
    )
    parser.add_argument(
        "--log-level",
        default=DEFAULT_LOG_LEVEL,
        choices=["critical", "error", "warning", "info", "debug", "trace"],
        help="Uvicorn log level (default: %(default)s)",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload (development only; not recommended in production)",
    )
    parser.add_argument(
        "--no-access-log",
        action="store_true",
        help="Disable access log output",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        workers=args.workers,
        log_level=args.log_level,
        reload=args.reload,
        access_log=not args.no_access_log,
    )


if __name__ == "__main__":
    main()
