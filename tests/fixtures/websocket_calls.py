from collections.abc import Callable, Sequence
from typing import Any

from fastapi_canon import WebSocketNamespace
from fastapi_canon.websockets import Limits, Middleware
from fastapi_canon.websockets.namespace import declare_socket
from fastapi_canon.websockets.server import WebSocketServer
from tests.fixtures.websockets import Services


def server_for(
    namespace: WebSocketNamespace,
    *services: object,
    resolver: Any = None,
    limits: Limits | None = None,
    middleware: Sequence[Middleware] = (),
) -> WebSocketServer:
    return WebSocketServer.from_protocol(
        namespace.freeze(),
        resolver=Services(*services) if resolver is None else resolver,
        limits=limits,
        middleware=middleware,
    )


def socket_of[Handler: Callable[..., Any]](
    channel: WebSocketNamespace, name: str | None = None, /, **options: Any
) -> Callable[[Handler], Handler]:
    def decorate(handler: Handler) -> Handler:
        declare_socket(channel, handler, name=name, **options)
        return handler

    return decorate
