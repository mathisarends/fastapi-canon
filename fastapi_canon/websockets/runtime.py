from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from typing import Any

from .connection import Limits, RpcRejection, RpcWebSocket
from .endpoints import (
    RpcAnyEndpoint,
    RpcEndpoint,
    RpcSocketEndpoint,
    RpcStreamEndpoint,
    endpoint_options,
)
from .frame_sessions import SocketSession, StreamSession
from .handshakes import accept_connection, accepted
from .middleware import (
    RpcStreamScope,
    ServingState,
    record_rejection,
    serving_scope,
    stream_scope,
)
from .options import ServeOptions
from .sessions import RpcSession


async def serve(
    endpoint: RpcAnyEndpoint, socket: RpcWebSocket, options: ServeOptions
) -> None:
    options = endpoint_options(endpoint, options)
    async with (
        endpoint.service.drain.session(socket) as session,
        serving_scope(endpoint, socket, options.middleware) as state,
    ):
        if session is None:
            record_rejection(RpcRejection.UNAVAILABLE)
            return
        match endpoint:
            case RpcEndpoint():
                await _serve_rpc(endpoint, socket, _served(options, state), state=state)
            case RpcStreamEndpoint():
                await _serve_stream(
                    endpoint, socket, _served(options, state), state=state
                )
            case RpcSocketEndpoint():
                await _serve_socket(endpoint, socket, options, state=state)


def _served(options: ServeOptions, state: ServingState | None) -> ServeOptions:
    return replace(options, middleware=() if state is None else state.middleware)


async def _serve_rpc(
    endpoint: RpcEndpoint[Any],
    socket: RpcWebSocket,
    options: ServeOptions,
    *,
    state: ServingState | None,
) -> None:
    opened = await accept_connection(
        endpoint,
        socket,
        options,
        path_model=endpoint.path_model,
        activity=None if state is None else state.activity,
    )
    if opened is None:
        return
    async with accepted(socket, opened.connection):
        await opened.notify("connection_opened", opened.connection)
        rpc_session = RpcSession(opened, _limits(options))
        await rpc_session.run()


async def _serve_stream(
    endpoint: RpcStreamEndpoint[Any],
    socket: RpcWebSocket,
    options: ServeOptions,
    *,
    state: ServingState | None,
) -> None:
    opened = await accept_connection(
        endpoint,
        socket,
        options,
        path_model=endpoint.stream.path_model,
        activity=None if state is None else state.activity,
    )
    if opened is None:
        return
    async with accepted(socket, opened.connection):
        await opened.notify("connection_opened", opened.connection)
        async with (
            stream_scope(
                RpcStreamScope(endpoint, opened.connection), options.middleware
            )
            if options.middleware
            else nullcontext()
        ):
            stream_session = StreamSession(opened, _limits(options))
            await stream_session.run()


async def _serve_socket(
    endpoint: RpcSocketEndpoint[Any],
    socket: RpcWebSocket,
    options: ServeOptions,
    *,
    state: ServingState | None,
) -> None:
    opened = await accept_connection(
        endpoint,
        socket,
        options,
        path_model=endpoint.socket.path_model,
        activity=None if state is None else state.activity,
    )
    if opened is None:
        return
    async with accepted(socket, opened.connection):
        await opened.notify("connection_opened", opened.connection)
        socket_session = SocketSession(opened, _limits(options))
        await socket_session.run()


def _limits(options: ServeOptions) -> Limits:
    return options.limits if options.limits is not None else Limits()
