import asyncio
import logging
import math
from collections.abc import Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager

logger = logging.getLogger(__name__)


def validate_grace_seconds(seconds: float) -> float:
    if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("grace_seconds must be finite and nonnegative")
    return seconds


class BackgroundShutdown:
    def __init__(self, grace_seconds: float) -> None:
        self.stopping = False
        self._grace_seconds = grace_seconds
        self._tasks: set[asyncio.Task[object]] = set()
        self._active: set[asyncio.Task[object]] = set()

    def task(self) -> AbstractContextManager[None]:
        return self._track(self._tasks)

    def operation(self) -> AbstractContextManager[None]:
        return self._track(self._active)

    def stop(self, timers: ExitStack) -> None:
        self.stopping = True
        _cancel(self._tasks - self._active)
        if not self._active:
            return
        if self._grace_seconds == 0:
            self._cancel_active()
            return
        logger.info(
            "Waiting up to %s seconds for %d background operations",
            self._grace_seconds,
            len(self._active),
        )
        timer = asyncio.get_running_loop().call_later(
            self._grace_seconds, self._cancel_active
        )
        timers.callback(timer.cancel)

    @contextmanager
    def _track(self, tasks: set[asyncio.Task[object]]) -> Iterator[None]:
        if self.stopping:
            raise asyncio.CancelledError
        task = asyncio.current_task()
        assert task is not None
        tasks.add(task)
        try:
            yield
        finally:
            tasks.remove(task)

    def _cancel_active(self) -> None:
        if self._active:
            logger.info(
                "Cancelling %d unfinished background operations", len(self._active)
            )
        _cancel(self._active)


def _cancel(tasks: set[asyncio.Task[object]]) -> None:
    for task in tasks:
        if not task.cancelling():
            task.cancel()
