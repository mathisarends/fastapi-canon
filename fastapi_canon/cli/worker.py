import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Sequence
from pathlib import Path
from types import FrameType

from fastapi import FastAPI

from fastapi_canon.composition import worker_app
from fastapi_canon.errors import ConfigurationError

from .application import application_target, installed_application

logger = logging.getLogger(__name__)

_STOP_SIGNALS = tuple(
    getattr(signal, name)
    for name in ("SIGINT", "SIGTERM", "SIGBREAK")
    if hasattr(signal, name)
)


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon worker",
        description="Run a worker that the composition of an application declares.",
        epilog=(
            "The worker opens no port. Serve a worker that declares routers with an "
            "ASGI server instead. Exit codes: 0 stopped by a signal; 1 a listener "
            "failed; 2 invalid target."
        ),
    )
    parser.add_argument("name", help="Name of a Worker in Composition(workers=[...])")
    parser.add_argument(
        "--app", help="module:app or module:factory of the declaring application"
    )
    parser.add_argument(
        "--config",
        type=Path,
        action="append",
        help="Read the project app from fastapi-canon.toml or pyproject.toml",
    )
    args = parser.parse_args(arguments)
    try:
        target, root = application_target(args.app, args.config)
        with installed_application(target, root=root) as app:
            worker = worker_app(app, args.name)
        if worker.serves_routes:
            raise ConfigurationError(
                f"Worker {args.name!r} declares routers. Serve "
                f"composition.worker({args.name!r}) with an ASGI server."
            )
    except (ImportError, AttributeError, OSError, ValueError, TypeError) as error:
        print(error, file=sys.stderr)
        return 2
    asyncio.run(_run(worker.app, args.name))
    return 0


async def _run(app: FastAPI, name: str) -> None:
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()

    def stop(_signal: int, _frame: FrameType | None) -> None:
        loop.call_soon_threadsafe(stopping.set)

    previous = {number: signal.signal(number, stop) for number in _STOP_SIGNALS}
    try:
        async with app.router.lifespan_context(app):
            logger.info("Worker %s started", name)
            await stopping.wait()
            logger.info("Worker %s stops", name)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
