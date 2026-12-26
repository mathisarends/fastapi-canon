import asyncio
import logging
import sys
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager

logger = logging.getLogger(__name__)


class BackgroundShutdown:
    def __init__(self, grace_seconds: float) -> None:
        self.stopping = False
        self._exiting = False
        self._grace_seconds = grace_seconds
        self._tasks: set[asyncio.Task[object]] = set()
        self._active: set[asyncio.Task[object]] = set()

    def task(self) -> AbstractContextManager[None]:
        return self._track(self._tasks)

    def operation(self) -> AbstractContextManager[None]:
        return self._track(self._active)

    async def exit_process(self) -> None:
        running = self._tasks.copy()
        await self.stop()
        if running:
            await asyncio.wait(running)
        self._exiting = True
        asyncio.get_running_loop().call_soon(sys.exit, 1)

    async def stop(self) -> None:
        self.stopping = True
        _cancel(self._tasks - self._active)
        if self._active and self._grace_seconds > 0:
            logger.info(
                "Waiting up to %s seconds for %d background operations",
                self._grace_seconds,
                len(self._active),
            )
            await asyncio.wait(self._active, timeout=self._grace_seconds)
        if self._active:
            logger.info(
                "Cancelling %d unfinished background operations", len(self._active)
            )
            _cancel(self._active)

    @contextmanager
    def unwinding(self) -> Iterator[None]:
        try:
            yield
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if not self._exiting or task is None:
                raise
            task.uncancel()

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
