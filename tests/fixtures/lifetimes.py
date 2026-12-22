import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

import uvicorn


class Closable(Protocol):
    """A resource that releases itself asynchronously."""

    async def close(self) -> None:
        """Release the resource."""


@asynccontextmanager
async def cancelling(*tasks: asyncio.Task[Any]) -> AsyncIterator[None]:
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@asynccontextmanager
async def closed_after[T: Closable](resource: T) -> AsyncIterator[T]:
    try:
        yield resource
    finally:
        await resource.close()


@asynccontextmanager
async def uvicorn_running(
    server: uvicorn.Server, listener: socket.socket
) -> AsyncIterator[asyncio.Task[None]]:
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        yield serving
    finally:
        server.should_exit = True
        await asyncio.wait_for(serving, 5)
