from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from .access import apply_value_expiry
from .activity import NotifyActivity, notify_activity
from .connection import (
    STARTUP_EXPIRED,
    Connection,
    ConnectionExpiry,
    Disconnect,
    RpcConnectionClose,
    RpcReject,
    RpcRejection,
    RpcRejections,
    RpcWebSocket,
    rejection_for,
)
from .constants import LOGGER_NAME
from .dependencies import RpcResolver, as_resolver, connection_scope, context_values
from .drain import current_drain_session
from .endpoints import RpcAnyEndpoint, RpcEndpoint
from .middleware import current_serving, record_error, record_rejection
from .options import ServeOptions
from .path_params import WebSocketPathParams

logger: logging.Logger = logging.getLogger(LOGGER_NAME)


def map_rejection(
    error: Exception, rejections: RpcRejections | None
) -> RpcReject | None:
    try:
        return rejection_for(error, rejections)
    except Exception:
        logger.exception("RPC rejection mapper failed")
        return None


@dataclass(frozen=True, slots=True)
class AcceptedConnection[EndpointT: RpcAnyEndpoint]:
    endpoint: EndpointT
    socket: RpcWebSocket
    connection: Connection
    resolver: RpcResolver
    values: Mapping[type[Any], object]
    path: BaseModel | None
    options: ServeOptions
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
    activity: NotifyActivity | None,
) -> AcceptedConnection[EndpointT] | None:
    endpoint.service.freeze()
    resolver = as_resolver(options.resolver)
    values: dict[type[Any], object] = dict(context_values(options.context))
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
        await _reject(
            socket, RpcReject(RpcRejection.PROTOCOL_ERROR, "Unsupported subprotocol")
        )
        return None
    values[Connection] = connection
    path = _parsed_path(path_model, path_params)
    if path_model is not None and path is None:
        await _reject(
            socket, RpcReject(RpcRejection.NOT_FOUND, "Invalid path variable")
        )
        return None
    if path_model is not None:
        values[path_model] = path
    if not await _before_accept(socket, options, values):
        return None
    expiry = values.get(ConnectionExpiry)
    if isinstance(expiry, ConnectionExpiry):
        connection.expire_at(expiry.expires_at)
    apply_value_expiry(values, connection)
    if endpoint.service.drain.draining:
        await _reject(socket, RpcReject(RpcRejection.UNAVAILABLE, "Server restarting"))
        return None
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
        options,
        activity,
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


async def _before_accept(
    socket: RpcWebSocket, options: ServeOptions, values: dict[type[Any], object]
) -> bool:
    if options.before_accept is None:
        return True
    try:
        accepted_values = await options.before_accept(socket.handshake)
    except Exception as error:
        record_error(error)
        rejected = map_rejection(error, options.rejections)
        if rejected is None:
            logger.exception("RPC before_accept hook failed")
            rejected = RpcReject(RpcRejection.INTERNAL_ERROR, "Internal error")
        await _reject(socket, rejected)
        return False
    if accepted_values is not None:
        values.update(accepted_values)
    return True


async def _reject(socket: RpcWebSocket, rejected: RpcReject) -> None:
    record_rejection(rejected.rejection)
    await socket.reject(rejected.rejection, rejected.reason, headers=rejected.headers)
