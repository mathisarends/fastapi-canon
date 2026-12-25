from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple, TypedDict, Unpack

from fastapi import APIRouter as FastAPIRouter
from fastapi import WebSocket as FastAPIWebSocket
from starlette.routing import WebSocketRoute

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.traversal import iter_contract_routes

from .gates import Requirements
from .http import HttpRouter, IncludeRouterOptions, RouteDependency, RouterOptions

if TYPE_CHECKING:
    from fastapi_canon.error import AnyError, ErrorRegistry
    from fastapi_canon.websockets import (
        Limits,
        Middleware,
        SocketProtocol,
        WebSocketRoutes,
    )
    from fastapi_canon.websockets.namespace import WebSocket, WebSocketNamespace


class WebSocketOptions(TypedDict, total=False):
    version: int | None
    middleware: Sequence[Middleware]
    limits: Limits | None


class WebSocketRouter(HttpRouter):
    def __init__(
        self,
        *,
        websocket: WebSocket | None = None,
        **kwargs: Unpack[RouterOptions],
    ) -> None:
        self.owned_websocket = _declared_websocket(websocket, kwargs.get("namespace"))
        self.websocket_mounted = False
        self._websocket_routes: WebSocketRoutes | None = None
        self._group: WebSocketNamespace | None = None
        self._included: list[FastAPIRouter] = []
        super().__init__(**kwargs)

    @property
    def ws(self) -> WebSocketRoutes:
        if self._websocket_routes is None:
            from fastapi_canon.websockets import WebSocketRoutes

            self._websocket_routes = WebSocketRoutes(self.websocket_group)
        return self._websocket_routes

    @property
    def websocket_group(self) -> WebSocketNamespace:
        if self._group is None:
            from fastapi_canon.websockets.namespace import WebSocketNamespace

            dedicated = (
                self.owned_websocket is not None
                and self.owned_websocket.connection == "dedicated"
            )
            self._group = WebSocketNamespace(
                self.namespace or "",
                connection="dedicated" if dedicated else "shared",
            )
        return self._group

    @property
    def declares_operations(self) -> bool:
        group = self._group
        return group is not None and bool(group.routes or group.streams)

    @property
    def websocket_children(self) -> tuple[IncludedRouter, ...]:
        return tuple(canon_routers(self._included))

    @property
    def declares_websocket(self) -> bool:
        return (
            self.owned_websocket is not None
            or self._group is not None
            or any(child.router.declares_websocket for child in self.websocket_children)
        )

    @property
    def error_registries(self) -> tuple[ErrorRegistry, ...]:
        registries = super().error_registries
        group = self._group
        registry = None if group is None else group.error_registry
        if registry is None or any(registry is item for item in registries):
            return registries
        return (*registries, registry)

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
        self._included.append(router)

    def mounted_websocket(self, registries: Sequence[ErrorRegistry]) -> None:
        self.websocket_mounted = True
        self._included_error_registries.extend(registries)

    def stream[Stream: Callable[..., Any]](
        self,
        path: str,
        *,
        content_type: str | None = None,
        input_content_type: str | None = None,
        summary: str | None = None,
        name: str | None = None,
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
        summary: str | None = None,
        name: str | None = None,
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


class IncludedRouter(NamedTuple):
    router: WebSocketRouter
    dependencies: bool


def canon_routers(
    routers: Iterable[FastAPIRouter], *, dependencies: bool = False
) -> Iterator[IncludedRouter]:
    for router in routers:
        if isinstance(router, WebSocketRouter):
            yield IncludedRouter(router, dependencies)
            continue
        included = [
            child
            for route in router.routes
            if isinstance(
                child := getattr(route, "original_router", None), FastAPIRouter
            )
        ]
        yield from canon_routers(
            included, dependencies=dependencies or bool(router.dependencies)
        )


def _declared_websocket(
    websocket: WebSocket | None, namespace: str | None
) -> WebSocket | None:
    if websocket is None:
        return None
    from fastapi_canon.websockets.namespace import WebSocket

    raw: object = websocket
    if not isinstance(raw, WebSocket):
        raise ConfigurationError("websocket= expects a WebSocket")
    if websocket.connection == "dedicated" and not namespace:
        raise ConfigurationError("A router with a dedicated WebSocket needs namespace=")
    return websocket


def _websocket_path(path: str) -> str:
    return re.sub(r"\{[^}:]+(?=[:}])", "{parameter", path)
