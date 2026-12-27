import argparse
import sys
from collections.abc import Sequence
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
    if log_config is None:
        uvicorn.run(app, host=host, port=port)
    else:
        uvicorn.run(app, host=host, port=port, log_config=log_config, access_log=False)
