import asyncio
import inspect
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from types import NoneType
from typing import Annotated, Any, cast, get_type_hints

from fastapi import Depends, WebSocket, WebSocketDisconnect
from fastapi.websockets import WebSocketState
from starlette.exceptions import HTTPException
from starlette.types import Scope

from fastapi_canon.error import installed_catalog, registry_scope
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing import (
    ADMISSION,
    IdentityScope,
    admission_scope,
    finish_admission,
    identity_scope,
)
from fastapi_canon.websockets.connection import (
    Disconnect,
    Handshake,
    RpcConnectionClose,
)
from fastapi_canon.websockets.endpoints import RpcAnyEndpoint
from fastapi_canon.websockets.middleware import (
    RpcMiddlewareLike,
    ServingState,
    serving_scope,
)
from fastapi_canon.websockets.options import ServeOptions
from fastapi_canon.websockets.runtime import serve
from fastapi_canon.websockets.websocket import CLOSE_CODES, close_reason

from .dishka import connection_resolver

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
        await self._websocket.accept(subprotocol=subprotocol)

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


def add_websocket_middleware(scope: Scope, middleware: RpcMiddlewareLike) -> None:
    scope.setdefault(_MIDDLEWARE_KEY, []).insert(0, middleware)


def observed_admission(
    endpoint: RpcAnyEndpoint,
) -> Callable[[WebSocket], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def admit(websocket: WebSocket) -> AsyncGenerator[None]:
        if ADMISSION in websocket.scope:
            yield
            return
        installed = websocket.scope.get(_MIDDLEWARE_KEY, ())
        async with (
            serving_scope(
                endpoint, FastApiSocket(websocket), defaults=installed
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


def endpoint_handler(
    endpoint: RpcAnyEndpoint, context: Callable[..., Awaitable[Any]] | None
) -> Callable[..., Awaitable[None]]:
    async def respond(websocket: WebSocket, values: dict[type[Any], object]) -> None:
        await finish_admission(websocket)
        identities = identity_scope(websocket)
        options = ServeOptions(
            resolver=connection_resolver(websocket),
            context={**values, **identities.values(), IdentityScope: identities},
        )
        await serve_websocket(endpoint, websocket, options)

    if context is None:

        async def handler(websocket: WebSocket) -> None:
            await respond(websocket, {})

        return handler
    provided = context_type(context)

    async def handler_with_context(
        websocket: WebSocket, value: Annotated[Any, Depends(context)]
    ) -> None:
        await respond(websocket, {provided: value})

    return handler_with_context


def context_type(function: Callable[..., Any]) -> type[Any]:
    if not callable(function) or inspect.isclass(function):
        raise ConfigurationError(f"context= expects a function, got {function!r}")
    result = get_type_hints(function).get("return")
    if result in (Any, object, NoneType) or not inspect.isclass(result):
        raise ConfigurationError(
            f"context= function {getattr(function, '__qualname__', function)!r} "
            "needs a concrete class as its return annotation"
        )
    return result


async def serve_websocket(
    endpoint: RpcAnyEndpoint,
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
    return None if declared is None else (declared.status, declared.code)
