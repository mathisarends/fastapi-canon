import asyncio
import logging
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager

logger = logging.getLogger(__name__)


class Shutdown:
    def __init__(self, signal: asyncio.Event) -> None:
        self._signal = signal

    @property
    def requested(self) -> bool:
        return self._signal.is_set()

    async def wait(self) -> None:
        await self._signal.wait()


class BackgroundShutdown:
    def __init__(self, grace_seconds: float) -> None:
        self._signal = asyncio.Event()
        self.signal = Shutdown(self._signal)
        self._grace_seconds = grace_seconds
        self._tasks: set[asyncio.Task[object]] = set()
        self._active: set[asyncio.Task[object]] = set()

    @property
    def stopping(self) -> bool:
        return self.signal.requested

    def task(self) -> AbstractContextManager[None]:
        return self._track(self._tasks)

    def operation(self) -> AbstractContextManager[None]:
        return self._track(self._active)

    async def stop(self) -> None:
        self._signal.set()
        _cancel(self._tasks - self._active)
        if self._active and self._grace_seconds > 0:
            logger.info(
                "Waiting up to %s seconds for %d background operations",
                self._grace_seconds,
                len(self._active),
            )
            await asyncio.wait(self._active, timeout=self._grace_seconds)
        if self._active:
            names = {task.get_name() for task in self._active}
            logger.info(
                "Cancelling %d unfinished background operations: %s",
                len(self._active),
                ", ".join(sorted(names)),
            )
            _cancel(self._active)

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


def _cancel(tasks: set[asyncio.Task[object]]) -> None:
    for task in tasks:
        if not task.cancelling():
            task.cancel()
