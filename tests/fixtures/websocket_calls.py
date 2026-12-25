from collections.abc import Callable, Sequence
from typing import Any

from fastapi_canon import Router
from fastapi_canon.websockets import Limits, Middleware
from fastapi_canon.websockets.groups import OperationGroup, declare_socket
from fastapi_canon.websockets.server import WebSocketServer
from tests.fixtures.websockets import Services


def group_of(router: Router) -> OperationGroup:
    group = router.ws._group
    return group.snapshot(raises=router.raises) if router.raises else group


def server_for(
    source: Router | OperationGroup,
    *services: object,
    resolver: Any = None,
    limits: Limits | None = None,
    middleware: Sequence[Middleware] = (),
) -> WebSocketServer:
    group = group_of(source) if isinstance(source, Router) else source
    return WebSocketServer.from_protocol(
        group.freeze(),
        resolver=Services(*services) if resolver is None else resolver,
        limits=limits,
        middleware=middleware,
    )


def socket_of[Handler: Callable[..., Any]](
    router: Router, name: str | None = None, /, **options: Any
) -> Callable[[Handler], Handler]:
    def decorate(handler: Handler) -> Handler:
        declare_socket(group_of(router), handler, name=name, **options)
        return handler

    return decorate
