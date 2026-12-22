from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import WebSocket
from starlette.requests import HTTPConnection

from .injection import ADMISSION, VerifiedIdentities, identity_scope


@asynccontextmanager
async def admission_scope(socket: WebSocket) -> AsyncGenerator[None]:
    if ADMISSION in socket.scope:
        yield
        return
    async with AsyncExitStack() as stack:
        await _open_request_container(socket, stack)
        socket.scope[ADMISSION] = stack
        try:
            yield
        finally:
            socket.scope.pop(ADMISSION, None)


async def finish_admission(socket: WebSocket) -> None:
    stack: AsyncExitStack = socket.scope[ADMISSION]
    await stack.aclose()


async def _open_request_container(socket: WebSocket, stack: AsyncExitStack) -> None:
    session = getattr(socket.state, "dishka_container", None)
    if session is None:
        return
    socket.state.dishka_container = await stack.enter_async_context(
        session(
            {
                WebSocket: socket,
                HTTPConnection: socket,
                VerifiedIdentities: identity_scope(socket),
            }
        )
    )
    stack.callback(setattr, socket.state, "dishka_container", session)
