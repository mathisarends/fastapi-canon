from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from fastapi import APIRouter
from starlette.types import Scope

from fastapi_canon.websockets.connection import Limits, RpcBeforeAccept, RpcRejections
from fastapi_canon.websockets.dependencies import RpcResolverLike
from fastapi_canon.websockets.drain import RpcDrain
from fastapi_canon.websockets.errors import RpcErrorMapper, RpcRejectionDeclaration
from fastapi_canon.websockets.middleware import RpcMiddlewareLike
from fastapi_canon.websockets.namespace import WebSocketNamespace
from fastapi_canon.websockets.options import DefinitionOptions, ServeOptions

from .handlers import router_handlers
from .resolution import FastApiResolver
from .routers import DefinitionRoutes


def add_websocket_middleware(scope: Scope, middleware: RpcMiddlewareLike) -> None:
    scope.setdefault("fastapi_canon.websockets.middleware", []).insert(0, middleware)


class CanonWebSocketRouter(DefinitionRoutes, APIRouter):  # type: ignore[misc]  # Canon mounts typed endpoints; inherited ASGI mounts are not supported.
    def __init__(
        self,
        path: str | None = None,
        *,
        namespaces: Sequence[WebSocketNamespace] | None = None,
        version: int = 1,
        context: Callable[..., Awaitable[Any]] | None = None,
        resolver: RpcResolverLike | FastApiResolver | None = None,
        hooks: Sequence[Callable[..., Any]] = (),
        rejects: Sequence[RpcRejectionDeclaration] = (),
        rejections: RpcRejections | None = None,
        middleware: Sequence[RpcMiddlewareLike] = (),
        error_mapper: RpcErrorMapper | None = None,
        limits: Limits | None = None,
        drain: RpcDrain | None = None,
        prefix: str = "",
        before_accept: RpcBeforeAccept | None = None,
    ) -> None:
        handlers = router_handlers(
            DefinitionOptions(
                version=version,
                error_mapper=error_mapper,
                limits=limits,
                middleware=middleware,
                drain=drain,
                rejects=rejects,
            ),
            ServeOptions(
                error_mapper=error_mapper,
                limits=limits,
                before_accept=before_accept,
                rejections=rejections,
                middleware=tuple(middleware),
            ),
            resolver=resolver,
            context=context,
            hooks=hooks,
        )
        super().__init__(prefix=prefix)
        self.bind_definition(self, handlers, path=path, namespaces=namespaces)
