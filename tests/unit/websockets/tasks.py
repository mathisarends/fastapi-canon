import asyncio
from contextlib import asynccontextmanager, contextmanager

from fastapi_canon.websockets import runtime
from fastapi_canon.websockets.middleware import serving_scope
from fastapi_canon.websockets.options import ServeOptions
from fastapi_canon.websockets.testing import SocketFaults


async def serve(service, socket, options=None):
    path = socket.handshake.path
    endpoint = next(item for item in service.endpoints if item.match(path) is not None)
    async with serving_scope(endpoint, socket):
        await runtime.serve(endpoint, socket, options or ServeOptions())


class TrackedApp:
    def __init__(self, app):
        self.app = app
        self.tasks = []

    async def __call__(self, scope, receive, send):
        self.tasks.append(asyncio.current_task())
        await self.app(scope, receive, send)


@asynccontextmanager
async def disconnected(socket):
    try:
        yield socket
    finally:
        await socket.client_disconnect()


@asynccontextmanager
async def served(service, socket, options=None):
    task = asyncio.create_task(serve(service, socket, options))
    try:
        yield task
    finally:
        await socket.client_disconnect()
        await asyncio.wait_for(task, 1)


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
