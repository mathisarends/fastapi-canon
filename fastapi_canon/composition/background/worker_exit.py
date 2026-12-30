import asyncio
import signal
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager


class WorkerExit:
    def __init__(self) -> None:
        self._failure: Exception | None = None
        self._lifespan: asyncio.Task[object] | None = None
        self._cancelled = False

    @property
    def failure(self) -> Exception | None:
        return self._failure

    def request(self, failure: Exception) -> None:
        if self._failure is not None:
            return
        self._failure = failure
        if _server_handles_sigterm():
            signal.raise_signal(signal.SIGTERM)
        elif self._lifespan is not None:
            self._cancelled = True
            self._lifespan.cancel()

    @contextmanager
    def supervise(self) -> Iterator[None]:
        self._lifespan = asyncio.current_task()
        try:
            yield
        except asyncio.CancelledError:
            if not self._cancelled or self._lifespan is None:
                raise
            self._lifespan.uncancel()

    def finish(self) -> None:
        if self._failure is not None:
            loop = asyncio.get_running_loop()
            loop.call_soon(_exit_before_server_repeats_sigterm, self._lifespan)


def _server_handles_sigterm() -> bool:
    main_thread = threading.current_thread() is threading.main_thread()
    return main_thread and callable(signal.getsignal(signal.SIGTERM))


def _exit_before_server_repeats_sigterm(
    lifespan: asyncio.Task[object] | None,
) -> None:
    if lifespan is None or lifespan.done():
        sys.exit(1)
    lifespan.add_done_callback(lambda _: sys.exit(1))
