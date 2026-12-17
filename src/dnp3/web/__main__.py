"""Command line: python -m dnp3.web"""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import Sequence
from pathlib import Path

from aiohttp import web

from dnp3.web.server import create_app

MAX_PORT = 65535


def _port(text: str) -> int:
    value = int(text)
    if not 1 <= value <= MAX_PORT:
        raise argparse.ArgumentTypeError(f"port must be 1 to {MAX_PORT}")
    return value


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m dnp3.web", description="Browser GUI for the dnp3py master.")
    # Listening on every address is the point: the page is opened from another machine or from outside a container.
    parser.add_argument("--host", default="0.0.0.0", help="address to listen on (default 0.0.0.0)")  # nosec B104
    parser.add_argument("--port", type=_port, default=8080, help="port to listen on (default 8080)")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("DNP3_WEB_DATA", "dnp3-web-data")),
        help="folder for settings.json and profile.json (default $DNP3_WEB_DATA or ./dnp3-web-data)",
    )
    parser.add_argument("--max-frames", type=_positive, default=50_000, help="frames kept in the log (default 50000)")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    web.run_app(create_app(data_dir=args.data_dir, max_frames=args.max_frames), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
