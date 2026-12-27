import argparse
import errno
import logging
import socket
import sys
from collections.abc import Sequence
from contextlib import ExitStack, suppress
from pathlib import Path

from fastapi import FastAPI

from fastapi_canon.composition import server_logging
from fastapi_canon.errors import ConfigurationError

from .application import application_target, installed_application

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon serve",
        description="Serve an application with Uvicorn and its Canon logging.",
        epilog="Exit codes: 0 stopped by a signal; 2 invalid target; 3 failed startup.",
    )
    add_target_arguments(parser)
    parser.add_argument("--host", default=DEFAULT_HOST, help="Address to bind")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port to bind")
    args = parser.parse_args(arguments)
    try:
        target, root = application_target(args.app, args.config)
        with installed_application(target, root=root) as app:
            serve(app, host=args.host, port=args.port)
    except (ImportError, AttributeError, OSError, ValueError, TypeError) as error:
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


def serve(app: FastAPI, *, host: str, port: int) -> None:
    try:
        import uvicorn  # noqa: PLC0415 -- load the optional server only when used
    except ImportError:
        raise ConfigurationError(
            'Install "fastapi-canon[server]" to serve an application.'
        ) from None
    log_config = server_logging(app)
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_config=log_config or uvicorn.config.LOGGING_CONFIG,
        access_log=log_config is None,
    )
    logger = logging.getLogger("uvicorn.error")
    if config.workers > 1:
        logger.error("Run one process per replica. Unset WEB_CONCURRENCY.")
        raise SystemExit(3)

    class Server(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            await super().startup(sockets=sockets)
            if not self.started:
                raise SystemExit(3)
            logger.info("Uvicorn running on %s (Press CTRL+C to quit)", address)

    with ExitStack() as stack:
        try:
            listeners = _bind(stack, host, port, backlog=config.backlog)
        except (OSError, OverflowError, ConfigurationError) as error:
            logger.error("Cannot listen on %s:%d: %s", host, port, error)
            raise SystemExit(3) from None
        hostname = host or listeners[0].getsockname()[0]
        if ":" in hostname:
            hostname = f"[{hostname}]"
        address = f"http://{hostname}:{listeners[0].getsockname()[1]}"
        with suppress(KeyboardInterrupt):
            Server(config).run(sockets=listeners)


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
