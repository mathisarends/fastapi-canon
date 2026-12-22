import asyncio
from contextlib import asynccontextmanager, contextmanager

from fastapi_canon.websockets.testing import SocketFaults


@asynccontextmanager
async def disconnected(socket):
    try:
        yield socket
    finally:
        await socket.client_disconnect()


@asynccontextmanager
async def served(app, socket, options=None):
    task = asyncio.create_task(app.serve(socket, options))
    try:
        yield task
    finally:
        await socket.client_disconnect()
        await asyncio.wait_for(task, 1)


@asynccontextmanager
async def serving_all(app, sockets):
    tasks = [asyncio.create_task(app.serve(socket)) for socket in sockets]
    try:
        yield tasks
    finally:
        for socket in sockets:
            await socket.client_disconnect()
        await asyncio.gather(*tasks, return_exceptions=True)


@asynccontextmanager
async def released(event):
    try:
        yield event
    finally:
        event.set()


@contextmanager
def blocked_writes():
    faults = SocketFaults()
    faults.block()
    try:
        yield faults
    finally:
        faults.unblock()
