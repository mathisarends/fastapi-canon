import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Sequence
from contextlib import AsyncExitStack
from types import FrameType

from fastapi import FastAPI

from fastapi_canon.composition import process_logging, worker_app
from fastapi_canon.errors import ConfigurationError

from .application import application_target, installed_application
from .serve import DEFAULT_HOST, DEFAULT_PORT, add_target_arguments, serve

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
            "A worker without routers opens no port. Exit codes: 0 stopped by a "
            "signal; 1 a listener or the shutdown failed; 2 invalid target; "
            "3 failed startup."
        ),
    )
    parser.add_argument("name", help="Name of a Worker in Composition(workers=[...])")
    add_target_arguments(parser)
    parser.add_argument("--host", default=DEFAULT_HOST, help="Address for its routers")
    parser.add_argument(
        "--port", type=int, help=f"Port for its routers, {DEFAULT_PORT} if unset"
    )
    args = parser.parse_args(arguments)
    try:
        target, root = application_target(args.app, args.config)
        with installed_application(target, root=root) as app:
            worker = worker_app(app, args.name)
            if worker.serves_routes:
                port = DEFAULT_PORT if args.port is None else args.port
                serve(worker.app, host=args.host, port=port)
            elif args.port is not None:
                raise ConfigurationError(
                    f"Worker {args.name!r} declares no routers. Remove --port."
                )
            else:
                return _run_logged(worker.app, args.name)
    except (ImportError, AttributeError, OSError, ValueError, TypeError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


def _run_logged(app: FastAPI, name: str) -> int:
    with process_logging(app):
        try:
            return asyncio.run(_run(app, name))
        except Exception:
            logger.exception(
                "Worker %s failed to stop",
                name,
                extra={"event": "service.shutdown_failed"},
            )
            return 1


async def _run(app: FastAPI, name: str) -> int:
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()

    def stop(_signal: int, _frame: FrameType | None) -> None:
        loop.call_soon_threadsafe(stopping.set)

    previous = {number: signal.signal(number, stop) for number in _STOP_SIGNALS}
    try:
        async with AsyncExitStack() as stack:
            try:
                await stack.enter_async_context(app.router.lifespan_context(app))
            except Exception:
                logger.exception(
                    "Worker %s failed to start",
                    name,
                    extra={"event": "service.startup_failed"},
                )
                return 3
            logger.info("Worker %s started", name, extra={"event": "service.started"})
            await stopping.wait()
        logger.info("Worker %s stopped", name, extra={"event": "service.stopped"})
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    return 0
