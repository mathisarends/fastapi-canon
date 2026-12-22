from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from .connection import RpcWebSocket
from .endpoints import (
    RpcAnyEndpoint,
    RpcEndpoint,
    RpcSocketEndpoint,
    RpcStreamEndpoint,
)
from .frame_sessions import SocketSession, StreamSession
from .handshakes import accept_connection, accepted
from .middleware import RpcStreamScope, stream_scope
from .options import ServeOptions
from .sessions import RpcSession


async def serve(
    endpoint: RpcAnyEndpoint, socket: RpcWebSocket, options: ServeOptions
) -> None:
    async with endpoint.service.drain.session():
        match endpoint:
            case RpcEndpoint():
                await _serve_rpc(endpoint, socket, options)
            case RpcStreamEndpoint():
                await _serve_stream(endpoint, socket, options)
            case RpcSocketEndpoint():
                await _serve_socket(endpoint, socket, options)


async def _serve_rpc(
    endpoint: RpcEndpoint[Any], socket: RpcWebSocket, options: ServeOptions
) -> None:
    opened = await accept_connection(
        endpoint, socket, options, path_model=endpoint.path_model
    )
    async with accepted(socket, opened.connection):
        await opened.notify("connection_opened", opened.connection)
        rpc_session = RpcSession(opened, endpoint.limits)
        await rpc_session.run()


async def _serve_stream(
    endpoint: RpcStreamEndpoint[Any], socket: RpcWebSocket, options: ServeOptions
) -> None:
    opened = await accept_connection(
        endpoint, socket, options, path_model=endpoint.stream.path_model
    )
    async with accepted(socket, opened.connection):
        await opened.notify("connection_opened", opened.connection)
        async with (
            stream_scope(RpcStreamScope(endpoint, opened.connection), opened.middleware)
            if opened.middleware
            else nullcontext()
        ):
            stream_session = StreamSession(opened, endpoint.limits)
            await stream_session.run()


async def _serve_socket(
    endpoint: RpcSocketEndpoint[Any], socket: RpcWebSocket, options: ServeOptions
) -> None:
    opened = await accept_connection(
        endpoint, socket, options, path_model=endpoint.socket.path_model
    )
    async with accepted(socket, opened.connection):
        await opened.notify("connection_opened", opened.connection)
        socket_session = SocketSession(opened, endpoint.limits)
        await socket_session.run()
