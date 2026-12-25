from contextlib import nullcontext

from .connection import WebSocketConnection
from .endpoints import (
    AnyEndpoint,
    MethodEndpoint,
    SocketEndpoint,
    StreamEndpoint,
)
from .frame_sessions import SocketSession, StreamSession
from .handshakes import accept_connection, accepted
from .middleware import StreamScope, stream_scope
from .options import ServeOptions
from .sessions import CallSession


async def serve(
    endpoint: AnyEndpoint, socket: WebSocketConnection, options: ServeOptions
) -> None:
    async with options.drain.session():
        match endpoint:
            case MethodEndpoint():
                await _serve_websocket(endpoint, socket, options)
            case StreamEndpoint():
                await _serve_stream(endpoint, socket, options)
            case SocketEndpoint():
                await _serve_socket(endpoint, socket, options)


async def _serve_websocket(
    endpoint: MethodEndpoint, socket: WebSocketConnection, options: ServeOptions
) -> None:
    opened = await accept_connection(
        endpoint, socket, options, path_model=endpoint.path_model
    )
    if opened is None:
        return
    async with accepted(socket, opened.connection):
        await opened.notify("connection_opened", opened.connection)
        websocket_session = CallSession(opened, endpoint.limits)
        await websocket_session.run()


async def _serve_stream(
    endpoint: StreamEndpoint, socket: WebSocketConnection, options: ServeOptions
) -> None:
    opened = await accept_connection(
        endpoint, socket, options, path_model=endpoint.stream.path_model
    )
    if opened is None:
        return
    async with accepted(socket, opened.connection):
        await opened.notify("connection_opened", opened.connection)
        async with (
            stream_scope(StreamScope(endpoint, opened.connection), opened.middleware)
            if opened.middleware
            else nullcontext()
        ):
            stream_session = StreamSession(opened, endpoint.limits)
            await stream_session.run()


async def _serve_socket(
    endpoint: SocketEndpoint, socket: WebSocketConnection, options: ServeOptions
) -> None:
    opened = await accept_connection(
        endpoint, socket, options, path_model=endpoint.socket.path_model
    )
    if opened is None:
        return
    async with accepted(socket, opened.connection):
        await opened.notify("connection_opened", opened.connection)
        socket_session = SocketSession(opened, endpoint.limits)
        await socket_session.run()
