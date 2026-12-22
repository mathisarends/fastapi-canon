import asyncio
import time
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, nullcontext, suppress
from typing import cast

from fastapi import Response, WebSocket, WebSocketDisconnect
from fastapi.websockets import WebSocketState
from starlette.types import Message

from fastapi_canon.error import installed_catalog, registry_scope
from fastapi_canon.websockets.activity import notify_activity
from fastapi_canon.websockets.connection import (
    REJECTION_CLOSES,
    Connection,
    Disconnect,
    Handshake,
    RpcConnectionClose,
    RpcRejection,
    RpcRejections,
)
from fastapi_canon.websockets.endpoints import RpcAnyEndpoint
from fastapi_canon.websockets.handshakes import map_rejection
from fastapi_canon.websockets.middleware import (
    RpcMiddlewareLike,
    ServingState,
    current_serving,
    record_error,
    record_rejection,
    serving_scope,
)
from fastapi_canon.websockets.options import ServeOptions
from fastapi_canon.websockets.websocket import (
    CLOSE_CODES,
    REJECTION_CLOSE_CODES,
    close_reason,
)

OBSERVED_SOCKET_KEY = "fastapi_canon.websockets.observed_socket"
SERVING_KEY = "fastapi_canon.websockets.serving"
MIDDLEWARE_KEY = "fastapi_canon.websockets.middleware"

_HTTP_STATUS = {
    RpcRejection.UNAUTHORIZED: 401,
    RpcRejection.FORBIDDEN: 403,
    RpcRejection.NOT_FOUND: 404,
    RpcRejection.PROTOCOL_ERROR: 400,
    RpcRejection.UNAVAILABLE: 503,
    RpcRejection.INTERNAL_ERROR: 500,
}


class FastApiSocket:
    def __init__(self, websocket: WebSocket) -> None:
        self._websocket = websocket
        client = websocket.client
        self._handshake = Handshake(
            path=websocket.url.path,
            headers=dict(websocket.headers),
            query_params=dict(websocket.query_params),
            path_params=dict(websocket.path_params),
            subprotocols=tuple(websocket.scope.get("subprotocols", ())),
            client=None if client is None else (client.host, client.port),
        )

    @property
    def handshake(self) -> Handshake:
        return self._handshake

    async def accept(self, subprotocol: str | None = None) -> None:
        await self._websocket.accept(subprotocol=subprotocol)

    async def reject(
        self,
        rejection: RpcRejection,
        reason: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        await reject_websocket(self._websocket, rejection, reason, headers=headers)

    async def receive(self) -> str | bytes:
        message = await self._websocket.receive()
        if message["type"] == "websocket.disconnect":
            raise Disconnect(
                message.get("code") or 1000, str(message.get("reason", ""))
            )
        value = message.get("text")
        return cast(
            str | bytes, value if value is not None else message.get("bytes", b"")
        )

    async def send(self, message: str) -> None:
        try:
            await self._websocket.send_text(message)
        except WebSocketDisconnect as error:
            raise Disconnect(error.code, error.reason or "") from error

    async def send_bytes(self, data: bytes) -> None:
        try:
            await self._websocket.send_bytes(data)
        except WebSocketDisconnect as error:
            raise Disconnect(error.code, error.reason or "") from error

    async def close(self, close: RpcConnectionClose, reason: str) -> None:
        await self._websocket.close(CLOSE_CODES[close], close_reason(reason))


async def reject_websocket(
    websocket: WebSocket,
    rejection: RpcRejection,
    reason: str,
    *,
    headers: Mapping[str, str] | None = None,
) -> None:
    if "websocket.http.response" in websocket.scope.get("extensions", {}):
        await websocket.send_denial_response(
            Response(
                reason,
                status_code=_HTTP_STATUS[rejection],
                media_type="text/plain",
                headers=dict(headers if headers is not None else {}),
            )
        )
    else:
        await websocket.close(REJECTION_CLOSE_CODES[rejection], close_reason(reason))


async def serve_websocket(
    endpoint: RpcAnyEndpoint,
    websocket: WebSocket,
    options: ServeOptions | None = None,
) -> None:
    active = websocket.scope.get(SERVING_KEY)
    socket = (
        active.socket
        if isinstance(active, ServingState) and active.scope.endpoint is endpoint
        else FastApiSocket(websocket)
    )
    catalog = installed_catalog(websocket.scope.get("app"))
    with registry_scope(catalog):
        serving = asyncio.create_task(endpoint.serve(socket, options))
    task = asyncio.current_task()
    cancelling = task.cancelling() if task is not None else 0
    try:
        await asyncio.shield(serving)
    except asyncio.CancelledError as cancellation:
        if task is None or task.cancelling() == cancelling:
            return
        serving.cancel()
        while not serving.done():
            with suppress(asyncio.CancelledError):
                await asyncio.shield(serving)
        if not serving.cancelled():
            serving.result()
        raise cancellation


def reject_failures(
    rejections: RpcRejections | None,
) -> Callable[[WebSocket], AsyncGenerator[None, None]]:
    async def reject(websocket: WebSocket) -> AsyncGenerator[None, None]:
        try:
            yield
        except Exception as error:
            state = current_serving()
            if state is not None and websocket.scope.get(SERVING_KEY) is not state:
                state = None
            if state is not None:
                record_error(error)
            rejected = map_rejection(error, rejections)
            if rejected is None:
                raise
            observe = websocket.scope.get(OBSERVED_SOCKET_KEY)
            if observe is not None:
                websocket = await observe()
            await _close_rejected(websocket, state, rejected.rejection)
            if websocket.application_state is WebSocketState.CONNECTING:
                await reject_websocket(
                    websocket,
                    rejected.rejection,
                    rejected.reason,
                    headers=rejected.headers,
                )
            elif websocket.application_state is WebSocketState.CONNECTED:
                await websocket.close(
                    CLOSE_CODES[REJECTION_CLOSES[rejected.rejection]],
                    close_reason(rejected.reason),
                )

    return reject


async def _close_rejected(
    websocket: WebSocket, state: ServingState | None, rejection: RpcRejection
) -> None:
    if state is None:
        return
    if websocket.application_state is WebSocketState.CONNECTING:
        record_rejection(rejection)
    elif (
        websocket.application_state is WebSocketState.CONNECTED
        and state.scope.connection is not None
    ):
        observed = state.scope.connection
        observed.record_close(
            REJECTION_CLOSES[rejection], observed.close_reason, observed.raw_close_code
        )


def middleware_dependency(
    endpoint: RpcAnyEndpoint,
    middleware: Sequence[RpcMiddlewareLike],
    *,
    custom: bool = False,
) -> Callable[[WebSocket], AsyncGenerator[None, None]]:
    async def dependency(websocket: WebSocket) -> AsyncGenerator[None, None]:
        installed = websocket.scope.get(MIDDLEWARE_KEY, ())
        if not (installed or middleware or endpoint.middleware):
            yield
            return
        async with serving_scope(
            endpoint, FastApiSocket(websocket), middleware, defaults=installed
        ) as state:
            if state is None:
                yield
                return
            websocket.scope[SERVING_KEY] = state
            try:
                async with (
                    _custom_connection(websocket, state) if custom else nullcontext()
                ):
                    yield
            finally:
                websocket.scope.pop(SERVING_KEY, None)

    return dependency


@asynccontextmanager
async def _custom_connection(
    websocket: WebSocket, state: ServingState
) -> AsyncGenerator[None, None]:
    original_send, original_receive = websocket.send, websocket.receive
    connection: Connection | None = None

    def disconnected(code: int, reason: str) -> None:
        if connection is not None and not connection.closed:
            close = Disconnect(code, reason)
            connection.record_close(close.code, close.reason, close.raw_close_code)
            connection.mark_closed()

    async def opened() -> None:
        nonlocal connection
        connection = Connection.create(state.scope.endpoint.name, state.socket)
        connection.mark_accepted()
        state.scope.connection = connection
        state.accepted_at = time.perf_counter()
        await notify_activity(state.activity, "connection_opened", connection)

    async def send(message: Message) -> None:
        try:
            await original_send(message)
        except WebSocketDisconnect as error:
            disconnected(error.code, error.reason)
            raise
        if message["type"] == "websocket.accept" and state.scope.connection is None:
            await opened()
        elif message["type"] == "websocket.close":
            disconnected(message.get("code", 1000), message.get("reason") or "")

    async def receive() -> Message:
        message = await original_receive()
        if message["type"] == "websocket.disconnect":
            disconnected(message.get("code", 1000), message.get("reason") or "")
        return message

    async def observed_socket() -> WebSocket:
        observed = WebSocket(websocket.scope, receive=receive, send=send)
        observed.client_state = websocket.client_state
        observed.application_state = websocket.application_state
        state.socket = FastApiSocket(observed)
        if (
            websocket.application_state is WebSocketState.CONNECTED
            and state.scope.connection is None
        ):
            await opened()
        return observed

    websocket.scope[OBSERVED_SOCKET_KEY] = observed_socket
    try:
        yield
    except WebSocketDisconnect as error:
        state.disconnect_error = error
        if state.error is error:
            state.error = None
        disconnected(error.code, error.reason)
        raise
    except BaseException as error:
        if connection is not None and not connection.closed:
            connection.record_close(
                RpcConnectionClose.SHUTDOWN
                if isinstance(error, asyncio.CancelledError)
                else RpcConnectionClose.INTERNAL_ERROR
            )
        raise
    finally:
        websocket.scope.pop(OBSERVED_SOCKET_KEY, None)
        if connection is not None:
            connection.mark_closed()
