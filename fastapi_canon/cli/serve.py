from __future__ import annotations

import argparse
import errno
import logging
import socket
import sys
from collections.abc import Sequence
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from functools import partial
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI

from fastapi_canon.composition import server_logging
from fastapi_canon.composition.runtime import StartupError
from fastapi_canon.errors import ConfigurationError

from .application import application_target, installed_application

if TYPE_CHECKING:
    import uvicorn

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


_WS_PING_SECONDS = 20.0

_TARGET_ERRORS = (ImportError, AttributeError, OSError, ValueError, TypeError)


@dataclass(frozen=True, slots=True, kw_only=True)
class Timeouts:
    ws_ping_interval_seconds: float = _WS_PING_SECONDS
    ws_ping_timeout_seconds: float = _WS_PING_SECONDS
    graceful_shutdown_seconds: int | None = None


_UVICORN_TIMEOUTS = Timeouts()


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon serve",
        description="Serve an application with Uvicorn and its Canon logging.",
        epilog="Exit codes: 0 stopped by a signal; 2 invalid target; 3 failed startup.",
    )
    add_target_arguments(parser)
    parser.add_argument("--host", default=DEFAULT_HOST, help="Address to bind")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port to bind")
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Restart on changes below the project directory; for development",
    )
    parser.add_argument(
        "--ws-ping-interval",
        type=float,
        default=_WS_PING_SECONDS,
        help="Seconds between WebSocket pings",
    )
    parser.add_argument(
        "--ws-ping-timeout",
        type=float,
        default=_WS_PING_SECONDS,
        help="Seconds to wait for a WebSocket pong",
    )
    parser.add_argument(
        "--timeout-graceful-shutdown",
        type=int,
        help="Seconds to wait for open connections on shutdown; unlimited if unset",
    )
    args = parser.parse_args(arguments)
    timeouts = Timeouts(
        ws_ping_interval_seconds=args.ws_ping_interval,
        ws_ping_timeout_seconds=args.ws_ping_timeout,
        graceful_shutdown_seconds=args.timeout_graceful_shutdown,
    )
    try:
        target, root = application_target(args.app, args.config)
        if args.reload:
            _reload(target, root, host=args.host, port=args.port, timeouts=timeouts)
            return 0
        with installed_application(target, root=root) as app:
            serve(app, host=args.host, port=args.port, timeouts=timeouts)
    except _TARGET_ERRORS as error:
        print(error, file=sys.stderr)
        return 2
    return 0


def add_target_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--app", help="module:app or module:factory of the declaring application"
    )
    parser.add_argument(
        "--config",
        type=Path,
        action="append",
        help="Read the project app from fastapi-canon.toml or pyproject.toml",
    )


def serve(
    app: FastAPI, *, host: str, port: int, timeouts: Timeouts = _UVICORN_TIMEOUTS
) -> None:
    _require_uvicorn()
    config = _config(app, timeouts)
    with ExitStack() as stack:
        listeners = _listen(stack, host, port, backlog=config.backlog)
        _run(config, listeners, host=host)


def _reload(
    target: str, root: Path, *, host: str, port: int, timeouts: Timeouts
) -> None:
    _require_uvicorn()
    import uvicorn  # noqa: PLC0415 -- load the optional server only when used
    from uvicorn.supervisors import ChangeReload  # noqa: PLC0415 -- load the optional server only when used

    config = uvicorn.Config(target, reload=True, reload_dirs=[str(root)])
    serve_target = partial(_serve_reloaded, target, root, host=host, timeouts=timeouts)
    with ExitStack() as stack:
        listeners = _listen(stack, host, port, backlog=config.backlog)
        ChangeReload(config, target=serve_target, sockets=listeners).run()


def _serve_reloaded(
    target: str,
    root: Path,
    *,
    host: str,
    timeouts: Timeouts,
    sockets: list[socket.socket],
) -> None:
    try:
        with installed_application(target, root=root) as app:
            _run(_config(app, timeouts, reload=True), sockets, host=host)
    except _TARGET_ERRORS as error:
        print(error, file=sys.stderr)
        raise SystemExit(2) from None


def _config(
    app: FastAPI, timeouts: Timeouts, *, reload: bool = False
) -> uvicorn.Config:
    import uvicorn  # noqa: PLC0415 -- load the optional server only when used

    try:
        log_config = server_logging(app)
    except StartupError as error:
        print(error, file=sys.stderr)
        raise SystemExit(3) from None
    config = uvicorn.Config(
        app,
        reload=reload,
        ws_ping_interval=timeouts.ws_ping_interval_seconds,
        ws_ping_timeout=timeouts.ws_ping_timeout_seconds,
        timeout_graceful_shutdown=timeouts.graceful_shutdown_seconds,
        log_config=log_config or uvicorn.config.LOGGING_CONFIG,
        access_log=log_config is None,
    )
    if config.workers > 1:
        logging.getLogger("uvicorn.error").error(
            "Run one process per replica. Unset WEB_CONCURRENCY."
        )
        raise SystemExit(3)
    return config


def _run(config: uvicorn.Config, listeners: list[socket.socket], *, host: str) -> None:
    import uvicorn  # noqa: PLC0415 -- load the optional server only when used

    logger = logging.getLogger("uvicorn.error")
    hostname = host or listeners[0].getsockname()[0]
    if ":" in hostname:
        hostname = f"[{hostname}]"
    address = f"http://{hostname}:{listeners[0].getsockname()[1]}"

    class Server(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            await super().startup(sockets=sockets)
            if not self.started:
                raise SystemExit(3)
            logger.info("Uvicorn running on %s (Press CTRL+C to quit)", address)

    with suppress(KeyboardInterrupt):
        Server(config).run(sockets=listeners)


def _require_uvicorn() -> None:
    if find_spec("uvicorn") is None:
        raise ConfigurationError(
            'Install "fastapi-canon[server]" to serve an application.'
        )


def _listen(
    stack: ExitStack, host: str, port: int, *, backlog: int
) -> list[socket.socket]:
    try:
        return _bind(stack, host, port, backlog=backlog)
    except (OSError, OverflowError, ConfigurationError) as error:
        logging.getLogger("uvicorn.error").error(
            "Cannot listen on %s:%d: %s", host, port, error
        )
        raise SystemExit(3) from None


def _bind(
    stack: ExitStack, host: str, port: int, *, backlog: int
) -> list[socket.socket]:
    addresses = socket.getaddrinfo(
        host or None, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
    )
    endpoints = dict.fromkeys(
        (family, host if ":" in host else address[0])
        for family, _, _, _, address in addresses
    )
    listeners = []
    for family, ip in endpoints:
        try:
            listener = socket.create_server((ip, port), family=family, backlog=backlog)
        except OSError as error:
            if (
                error.errno in {errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT}
                and len(endpoints) > 1
            ):
                continue
            raise
        listeners.append(stack.enter_context(listener))
        port = listener.getsockname()[1]
    if not listeners:
        raise ConfigurationError(f"No usable address for {host!r}")
    return listeners
