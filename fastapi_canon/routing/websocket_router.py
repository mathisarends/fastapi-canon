from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any, TypedDict, Unpack

from fastapi import APIRouter as FastAPIRouter
from fastapi import WebSocket as FastAPIWebSocket
from fastapi.params import Depends
from starlette.routing import WebSocketRoute

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.traversal import iter_contract_routes

from .gates import Requirements
from .http import CanonRouter, IncludeRouterOptions, RouteDependency

if TYPE_CHECKING:
    from fastapi_canon.error import AnyError
    from fastapi_canon.websockets import Limits, MessageType, Middleware, SocketProtocol
    from fastapi_canon.websockets.namespace import WebSocket


class WebSocketOptions(TypedDict, total=False):
    version: int
    context: Callable[..., Awaitable[Any]] | None
    middleware: Sequence[Middleware]
    limits: Limits | None


class WebSocketRouter(CanonRouter):
    def add_api_websocket_route(
        self,
        path: str,
        endpoint: Callable[..., Any],
        name: str | None = None,
        *,
        dependencies: Sequence[RouteDependency] | None = None,
    ) -> None:
        self._check_websocket_route(
            self.prefix + path,
            endpoint,
        )
        key = _websocket_path(self.prefix + path)
        if any(
            key == _websocket_path(existing)
            for existing, route in iter_contract_routes(self.routes)
            if isinstance(getattr(route, "original_route", route), WebSocketRoute)
        ):
            raise ConfigurationError(f"Duplicate WebSocket path: {self.prefix + path}")
        super().add_api_websocket_route(
            path, endpoint, name=name, dependencies=dependencies
        )

    def add_websocket_route(
        self,
        path: str,
        endpoint: Callable[[FastAPIWebSocket], Awaitable[None]],
        name: str | None = None,
    ) -> None:
        self._check_websocket_route(path, endpoint)
        super().add_websocket_route(path, endpoint, name=name)

    def include_router(
        self, router: FastAPIRouter, **options: Unpack[IncludeRouterOptions]
    ) -> None:
        existing: set[str] | None = None
        prefix = self.prefix + options.get("prefix", "")
        routes = router.routes
        for path, route in iter_contract_routes(routes):
            if not isinstance(getattr(route, "original_route", route), WebSocketRoute):
                continue
            if existing is None:
                existing = {
                    _websocket_path(current)
                    for current, mounted in iter_contract_routes(self.routes)
                    if isinstance(
                        getattr(mounted, "original_route", mounted), WebSocketRoute
                    )
                }
            key = _websocket_path(prefix + path)
            if key in existing:
                raise ConfigurationError(f"Duplicate WebSocket path: {prefix + path}")
            self._check_websocket_route(prefix + path, route.endpoint)
            existing.add(key)
        super().include_router(router, **options)

    def include_websocket(self, endpoint: WebSocket) -> None:
        from fastapi_canon.websockets.adapters import mount_websocket

        self._included_error_registries.extend(mount_websocket(self, endpoint))

    def stream[Stream: Callable[..., Any]](
        self,
        path: str,
        *,
        content_type: str | None = None,
        input_content_type: str | None = None,
        summary: str | None = None,
        name: str | None = None,
        dependencies: Sequence[Depends] = (),
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        subprotocol: str | None = None,
        **options: Unpack[WebSocketOptions],
    ) -> Callable[[Stream], Stream]:
        from fastapi_canon.websockets.adapters import RouterMount, mount_stream

        mount = RouterMount.declare(
            self,
            path,
            requires=requires,
            raises=raises,
            dependencies=dependencies,
            name=name,
            subprotocol=subprotocol,
            **options,
        )

        def decorate(stream: Stream) -> Stream:
            registries = mount_stream(
                self,
                mount,
                stream,
                content_type=content_type,
                input_content_type=input_content_type,
                summary=summary,
            )
            self._included_error_registries.extend(registries)
            return stream

        return decorate

    def socket[Handler: Callable[..., Any]](
        self,
        path: str,
        *,
        protocol: SocketProtocol | None = None,
        messages: Sequence[MessageType] | None = None,
        summary: str | None = None,
        name: str | None = None,
        dependencies: Sequence[Depends] = (),
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        subprotocol: str | None = None,
        **options: Unpack[WebSocketOptions],
    ) -> Callable[[Handler], Handler]:
        from fastapi_canon.websockets.adapters import RouterMount, mount_socket

        mount = RouterMount.declare(
            self,
            path,
            requires=requires,
            raises=raises,
            dependencies=dependencies,
            name=name,
            subprotocol=subprotocol,
            **options,
        )

        def decorate(handler: Handler) -> Handler:
            registries = mount_socket(
                self,
                mount,
                handler,
                protocol=protocol,
                messages=messages,
                summary=summary,
            )
            self._included_error_registries.extend(registries)
            return handler

        return decorate

    def _check_websocket_route(
        self,
        path: str,
        endpoint: Callable[..., Any],
    ) -> None:
        if self.gate_dependencies and not hasattr(endpoint, "__canon_admission__"):
            raise ConfigurationError(
                f"Native WebSocket route {path!r} cannot inherit Canon gates. "
                "Use @router.socket for gates or put native "
                "handlers on a separate router."
            )


def _websocket_path(path: str) -> str:
    return re.sub(r"\{[^}:]+(?=[:}])", "{parameter", path)
