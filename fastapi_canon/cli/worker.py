import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from pathlib import Path
from types import FrameType

from fastapi_canon.composition import WorkerProcess
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.targets import application_path, resolve_worker

from .application import worker_target
from .serve import DEFAULT_HOST, DEFAULT_PORT, serve

logger = logging.getLogger(__name__)

_STOP_SIGNALS = tuple(
    getattr(signal, name)
    for name in ("SIGINT", "SIGTERM", "SIGBREAK")
    if hasattr(signal, name)
)


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon worker",
        description="Run the background work of a Worker.",
        epilog=(
            "A worker without routers opens no port. Exit codes: 0 stopped by a "
            "signal; 1 a listener or the shutdown failed; 2 invalid target; "
            "3 failed startup."
        ),
    )
    parser.add_argument(
        "--app",
        metavar="MODULE:WORKER",
        help="Worker or zero-argument factory; default: the only entry of workers "
        "in the project configuration",
    )
    parser.add_argument(
        "--config",
        type=Path,
        action="append",
        help="Read workers from fastapi-canon.toml or pyproject.toml",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="Address for its routers")
    parser.add_argument(
        "--port", type=int, help=f"Port for its routers, {DEFAULT_PORT} if unset"
    )
    args = parser.parse_args(arguments)
    try:
        target, root = worker_target(args.app, args.config)
        with application_path(root):
            worker = resolve_worker(target, root=root)
            if worker.routers:
                port = DEFAULT_PORT if args.port is None else args.port
                serve(worker.build(), host=args.host, port=port)
                return 0
            if args.port is not None:
                raise ConfigurationError(
                    f"Worker {worker.name!r} declares no routers. Remove --port."
                )
            process = WorkerProcess(worker)
            with process.logging():
                result = _run_logged(process.open, worker.name)
                return result if process.failure is None else 1
    except (ImportError, AttributeError, OSError, ValueError, TypeError) as error:
        print(error, file=sys.stderr)
        return 2


def _run_logged(
    lifespan: Callable[[], AbstractAsyncContextManager[object]], name: str
) -> int:
    try:
        return asyncio.run(_run(lifespan, name))
    except Exception:
        logger.exception(
            "Worker %s failed to stop",
            name,
            extra={"event": "service.shutdown_failed"},
        )
        return 1


async def _run(
    lifespan: Callable[[], AbstractAsyncContextManager[object]], name: str
) -> int:
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()

    def stop(_signal: int, _frame: FrameType | None) -> None:
        loop.call_soon_threadsafe(stopping.set)

    previous = {number: signal.signal(number, stop) for number in _STOP_SIGNALS}
    try:
        async with AsyncExitStack() as stack:
            try:
                await stack.enter_async_context(lifespan())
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
