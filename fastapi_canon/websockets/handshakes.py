from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError
from starlette.exceptions import HTTPException

from .access import apply_value_expiry
from .activity import NotifyActivity, notify_activity
from .connection import (
    STARTUP_EXPIRED,
    Connection,
    ConnectionExpiry,
    Disconnect,
    RpcConnectionClose,
    RpcWebSocket,
)
from .dependencies import EmptyResolver, RpcResolver, connection_scope
from .drain import RpcDrain, current_drain_session
from .endpoints import RpcAnyEndpoint, RpcEndpoint
from .middleware import RpcMiddlewareLike, current_serving
from .options import ServeOptions
from .path_params import WebSocketPathParams


@dataclass(frozen=True, slots=True)
class AcceptedConnection[EndpointT: RpcAnyEndpoint]:
    endpoint: EndpointT
    socket: RpcWebSocket
    connection: Connection
    resolver: RpcResolver
    values: Mapping[type[Any], object]
    path: BaseModel | None
    drain: RpcDrain
    middleware: tuple[RpcMiddlewareLike, ...]
    activity: NotifyActivity | None

    def scope(
        self, extra: Mapping[type[Any], object] | None = None
    ) -> AbstractAsyncContextManager[RpcResolver]:
        added = {} if extra is None else extra
        return connection_scope(self.resolver, {**self.values, **added})

    def path_arguments(self) -> Iterator[tuple[str, Any]]:
        return iter(()) if self.path is None else iter(self.path)

    async def notify(self, method: str, *args: object) -> None:
        await notify_activity(self.activity, method, *args)

    def ready_to_drain(self, begin: Callable[[], Awaitable[None]]) -> None:
        drain_session = current_drain_session()
        if drain_session is not None:
            drain_session.begin = begin
            drain_session.ready.set()


async def accept_connection[EndpointT: RpcAnyEndpoint](
    endpoint: EndpointT,
    socket: RpcWebSocket,
    options: ServeOptions,
    *,
    path_model: type[BaseModel] | None,
) -> AcceptedConnection[EndpointT]:
    endpoint.service.freeze()
    resolver = EmptyResolver() if options.resolver is None else options.resolver
    values = dict(options.context if options.context is not None else {})
    path_params = (
        socket.handshake.path_params or endpoint.match(socket.handshake.path) or {}
    )
    connection = Connection.create(endpoint.name, socket, path_params)
    _track_drain(endpoint, connection)
    state = current_serving()
    if state is not None:
        state.scope.connection = connection
    if (
        endpoint.subprotocol is not None
        and endpoint.subprotocol not in socket.handshake.subprotocols
    ):
        raise HTTPException(400, "Unsupported subprotocol")
    values[Connection] = connection
    path = _parsed_path(path_model, path_params)
    if path_model is not None and path is None:
        raise HTTPException(404, "Invalid path variable")
    if path_model is not None:
        values[path_model] = path
    expiry = values.get(ConnectionExpiry)
    if isinstance(expiry, ConnectionExpiry):
        connection.expire_at(expiry.expires_at)
    apply_value_expiry(values, connection)
    options.drain.ensure_open()
    await socket.accept(endpoint.subprotocol)
    connection.mark_accepted()
    if state is not None:
        state.accepted_at = time.perf_counter()
    return AcceptedConnection(
        endpoint,
        socket,
        connection,
        resolver,
        values,
        path,
        options.drain,
        () if state is None else state.middleware,
        None if state is None else state.activity,
    )


@asynccontextmanager
async def accepted(
    socket: RpcWebSocket,
    connection: Connection,
) -> AsyncGenerator[None, None]:
    task = asyncio.current_task()
    assert task is not None
    cancelling = task.cancelling()
    connection.track_startup(task)
    try:
        yield
    except asyncio.CancelledError as error:
        if (
            not error.args
            or error.args[0] is not STARTUP_EXPIRED
            or task.cancelling() != cancelling + 1
        ):
            if not connection.closed and connection.close_code is None:
                connection.record_close(RpcConnectionClose.SHUTDOWN)
            raise
        task.uncancel()
    except BaseException as error:
        if not connection.closed and connection.close_code is None:
            connection.record_close(
                RpcConnectionClose.SHUTDOWN
                if isinstance(error, asyncio.CancelledError)
                else RpcConnectionClose.INTERNAL_ERROR
            )
        raise
    finally:
        connection.track_startup(None)
        if not connection.closed:
            with suppress(Disconnect):
                await socket.close(
                    connection.close_code or RpcConnectionClose.NORMAL,
                    connection.close_reason,
                )
            connection.mark_closed()


def _track_drain(endpoint: RpcAnyEndpoint, connection: Connection) -> None:
    drain_session = current_drain_session()
    if drain_session is None:
        return
    drain_session.connection = connection
    if not isinstance(endpoint, RpcEndpoint):
        drain_session.ready.set()


def _parsed_path(
    path_model: type[BaseModel] | None, path_params: Mapping[str, str]
) -> BaseModel | None:
    if path_model is None or (
        issubclass(path_model, WebSocketPathParams)
        and path_model.missing_path_inputs(path_params)
    ):
        return None
    try:
        return path_model.model_validate(dict(path_params))
    except ValidationError:
        return None
