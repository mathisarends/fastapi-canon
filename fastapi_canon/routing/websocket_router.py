from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple, Unpack

from fastapi import APIRouter as FastAPIRouter, WebSocket as FastAPIWebSocket
from starlette.routing import WebSocketRoute

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.traversal import iter_contract_routes
from fastapi_canon.websocket_kwargs import WebSocketTransportKwargs

from .gates import Requirements
from .http import HttpRouter, HttpRouterKwargs, IncludeRouterKwargs, RouteDependency

if TYPE_CHECKING:
    from fastapi_canon.error.registry import AnyError, ErrorRegistry
    from fastapi_canon.websockets import (
        SocketProtocol,
        WebSocketRoutes,
    )
    from fastapi_canon.websockets.groups import OperationGroup
    from fastapi_canon.websockets.websocket import WebSocket


class RouterKwargs(HttpRouterKwargs, total=False):
    include: Sequence[FastAPIRouter]
    websocket: WebSocket | None


class WebSocketRouter(HttpRouter):
    def __init__(
        self,
        *,
        websocket: WebSocket | None = None,
        **kwargs: Unpack[HttpRouterKwargs],
    ) -> None:
        owned = _declared_websocket(websocket, kwargs.get("namespace"))
        super().__init__(**kwargs)
        self._sockets = WebSocketBindings(
            self.namespace, owned, self._included_error_registries
        )
        self._websocket_routes: WebSocketRoutes | None = None

    @property
    def ws(self) -> WebSocketRoutes:
        if self._websocket_routes is None:
            from fastapi_canon.websockets import WebSocketRoutes  # noqa: PLC0415 -- load the transport only when used

            self._websocket_routes = WebSocketRoutes(self._sockets.group)
        return self._websocket_routes

    @property
    def error_registries(self) -> tuple[ErrorRegistry, ...]:
        registries = super().error_registries
        registry = self._sockets.registry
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
        self, router: FastAPIRouter, **options: Unpack[IncludeRouterKwargs]
    ) -> None:
        candidate: object = router
        if not isinstance(candidate, FastAPIRouter):
            raise ConfigurationError("include_router expects an APIRouter instance")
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
        self._sockets.include(router)

    def stream[Stream: Callable[..., Any]](
        self,
        path: str,
        *,
        media_type: str | None = None,
        input_media_type: str | None = None,
        summary: str | None = None,
        name: str | None = None,
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        subprotocol: str | None = None,
        **options: Unpack[WebSocketTransportKwargs],
    ) -> Callable[[Stream], Stream]:
        if not isinstance(path, str):
            raise ConfigurationError('Use @router.stream("/path") with a string path.')

        from fastapi_canon.websockets.adapters import RouterMount, mount_stream  # noqa: PLC0415 -- load the transport only when used

        mount = RouterMount.declare(
            self,
            path,
            requires=requires,
            raises=raises,
            subprotocol=subprotocol,
            **options,
        )

        def decorate(stream: Stream) -> Stream:
            registries = mount_stream(
                self,
                mount,
                stream,
                name=name,
                media_type=media_type,
                input_media_type=input_media_type,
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
        **options: Unpack[WebSocketTransportKwargs],
    ) -> Callable[[Handler], Handler]:
        if not isinstance(path, str):
            raise ConfigurationError('Use @router.socket("/path") with a string path.')

        from fastapi_canon.websockets.adapters import RouterMount, mount_socket  # noqa: PLC0415 -- load the transport only when used

        mount = RouterMount.declare(
            self,
            path,
            requires=requires,
            raises=raises,
            subprotocol=subprotocol,
            **options,
        )

        def decorate(handler: Handler) -> Handler:
            registries = mount_socket(
                self,
                mount,
                handler,
                name=name,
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
                "Use @router.socket(path) for gates or put native "
                "handlers on a separate router."
            )


class WebSocketBindings:
    def __init__(
        self,
        namespace: str | None,
        owned: WebSocket | None,
        registries: list[ErrorRegistry],
    ) -> None:
        self.owned = owned
        self._included: list[FastAPIRouter] = []
        self.mounted = False
        self._namespace = namespace
        self._registries = registries
        self._group: OperationGroup | None = None

    @property
    def group(self) -> OperationGroup:
        if self._group is None:
            from fastapi_canon.websockets.groups import OperationGroup  # noqa: PLC0415 -- load the transport only when used

            self._group = OperationGroup(
                self._namespace or "",
                session=self.owned is not None and self.owned.session,
            )
        return self._group

    @property
    def registry(self) -> ErrorRegistry | None:
        return None if self._group is None else self._group.error_registry

    @property
    def has_operations(self) -> bool:
        group = self._group
        return group is not None and bool(group.routes or group.streams)

    @property
    def children(self) -> tuple[IncludedRouter, ...]:
        return tuple(canon_routers(self._included))

    @property
    def declared(self) -> bool:
        return (
            self.owned is not None
            or self._group is not None
            or any(websocket_bindings(child.router).declared for child in self.children)
        )

    def include(self, router: FastAPIRouter) -> None:
        self._included.append(router)

    def register(self, registries: Sequence[ErrorRegistry]) -> None:
        self.mounted = True
        self._registries.extend(registries)


class IncludedRouter(NamedTuple):
    router: WebSocketRouter
    dependencies: bool


def websocket_bindings(router: WebSocketRouter) -> WebSocketBindings:
    return router._sockets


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
    from fastapi_canon.websockets.websocket import WebSocket  # noqa: PLC0415 -- load the transport only when used

    raw: object = websocket
    if not isinstance(raw, WebSocket):
        raise ConfigurationError("websocket= expects a WebSocket")
    if websocket.session and not namespace:
        raise ConfigurationError("A router with a session connection needs namespace=")
    return websocket


def _websocket_path(path: str) -> str:
    return re.sub(r"\{[^}:]+(?=[:}])", "{parameter", path)
