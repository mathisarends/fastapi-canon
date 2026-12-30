import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from typing import cast

from fastapi import WebSocket, WebSocketDisconnect
from fastapi.websockets import WebSocketState
from starlette.exceptions import HTTPException
from starlette.types import Scope

from fastapi_canon.error import AnyError
from fastapi_canon.error.catalog import installed_catalog, registry_scope
from fastapi_canon.routing import (
    ADMISSION,
    admission_scope,
    finish_admission,
    handshake_declares,
)
from fastapi_canon.websockets.closing import CLOSE_CODES, close_reason
from fastapi_canon.websockets.connection import ConnectionClose, Disconnect, Handshake
from fastapi_canon.websockets.endpoints import AnyEndpoint, mounted_errors
from fastapi_canon.websockets.middleware import (
    Middleware,
    ServingState,
    serving_scope,
)
from fastapi_canon.websockets.mounting import mounted_endpoint
from fastapi_canon.websockets.options import ServeOptions
from fastapi_canon.websockets.runtime import serve

from .dishka import application_options

_SERVING_KEY = "fastapi_canon.websockets.serving"
_MIDDLEWARE_KEY = "fastapi_canon.websockets.middleware"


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
        try:
            await self._websocket.accept(subprotocol=subprotocol)
        except WebSocketDisconnect as error:
            raise Disconnect(error.code, error.reason or "") from error
        except OSError as error:
            raise Disconnect(1006) from error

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

    async def close(self, close: ConnectionClose, reason: str) -> None:
        await self._websocket.close(CLOSE_CODES[close], close_reason(reason))


def add_websocket_middleware(scope: Scope, middleware: Middleware) -> None:
    scope.setdefault(_MIDDLEWARE_KEY, []).insert(0, middleware)


class LocateEndpoint:
    def __init__(self, endpoint: AnyEndpoint) -> None:
        self._declared = endpoint
        self._mounted: dict[tuple[str, tuple[AnyError, ...]], AnyEndpoint] = {}

    def __call__(self, scope: Scope) -> AnyEndpoint:
        context = scope.get("fastapi", {}).get("effective_route_context")
        if not getattr(context, "path_format", None):
            context = scope.get("route")
        template = getattr(context, "path_format", None) or self._declared.path
        errors = mounted_errors(self._declared, getattr(context, "dependencies", ()))
        if template == self._declared.path and errors == self._declared.raises:
            return self._declared
        key = (template, errors)
        if key not in self._mounted:
            self._mounted[key] = mounted_endpoint(self._declared, template, errors)
        return self._mounted[key]


def observed_admission(
    locate: LocateEndpoint,
) -> Callable[[WebSocket], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def admit(websocket: WebSocket) -> AsyncGenerator[None]:
        if ADMISSION in websocket.scope:
            yield
            return
        installed = websocket.scope.get(_MIDDLEWARE_KEY, ())
        async with (
            serving_scope(
                locate(websocket.scope),
                FastApiSocket(websocket),
                defaults=installed,
            ) as state,
            admission_scope(websocket),
        ):
            websocket.scope[_SERVING_KEY] = state
            try:
                yield
            except Exception as error:
                if (
                    state is not None
                    and websocket.application_state is WebSocketState.CONNECTING
                ):
                    state.denial = _denial(websocket, error)
                raise

    return admit


def endpoint_handler(locate: LocateEndpoint) -> Callable[..., Awaitable[None]]:
    async def handler(websocket: WebSocket) -> None:
        await finish_admission(websocket)
        options = await application_options(websocket)
        await serve_websocket(locate(websocket.scope), websocket, options)

    return handler


async def serve_websocket(
    endpoint: AnyEndpoint,
    websocket: WebSocket,
    options: ServeOptions,
) -> None:
    state: ServingState | None = websocket.scope[_SERVING_KEY]
    socket = FastApiSocket(websocket) if state is None else state.socket
    catalog = installed_catalog(websocket.scope.get("app"))
    with registry_scope(catalog):
        serving = asyncio.create_task(serve(endpoint, socket, options))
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


def _denial(websocket: WebSocket, error: Exception) -> tuple[int, str] | None:
    if isinstance(error, HTTPException):
        return error.status_code, f"http_{error.status_code}"
    catalog = installed_catalog(websocket.app)
    declared = None if catalog is None else catalog.resolve(error)
    if declared is None:
        return None
    if not handshake_declares(websocket.scope, declared):
        return 500, "internal_error"
    return declared.status, declared.code
