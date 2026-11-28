import asyncio
from collections import OrderedDict
from collections.abc import Callable
from typing import NamedTuple

from fastapi_canon.integrations.websockets.protocol import (
    RpcEventOverflow,
    RpcNotificationDefinition,
)


class OutgoingMessage(NamedTuple):
    text: str
    event_name: str | None
    task_done: Callable[[], None]


class OutgoingQueues:
    """Bounded outgoing queues for one multiplexed RPC connection."""

    def __init__(self, capacity: int) -> None:
        self._priority: asyncio.Queue[str] = asyncio.Queue(capacity)
        self._events: dict[str, asyncio.Queue[str]] = {}
        self._ready_events: OrderedDict[str, asyncio.Queue[str]] = OrderedDict()
        self._ready = asyncio.Event()

    async def put(
        self, text: str, event: RpcNotificationDefinition | None = None
    ) -> bool:
        """Enqueue a frame and report whether it displaced a pending event."""
        if event is None:
            await self._priority.put(text)
            self._ready.set()
            return False

        queue = self._events.get(event.name)
        if queue is None:
            capacity = 1 if event.overflow is RpcEventOverflow.LATEST else event.buffer
            queue = asyncio.Queue(capacity or self._priority.maxsize)
            self._events[event.name] = queue

        dropped = queue.full() and event.overflow is not RpcEventOverflow.BLOCK
        if dropped:
            queue.get_nowait()
            queue.task_done()
        await queue.put(text)
        self._ready_events[event.name] = queue
        self._ready.set()
        return dropped

    async def get(self) -> OutgoingMessage:
        await self._ready.wait()
        name = None
        queue = self._priority
        if queue.empty():
            name, queue = self._ready_events.popitem(last=False)
        message = queue.get_nowait()
        if name is not None and not queue.empty():
            self._ready_events[name] = queue
        if self._priority.empty() and not self._ready_events:
            self._ready.clear()
        return OutgoingMessage(message, name, queue.task_done)

    async def join(self) -> None:
        await asyncio.gather(
            self._priority.join(), *(q.join() for q in self._events.values())
        )
