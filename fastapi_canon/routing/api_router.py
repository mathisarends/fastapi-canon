from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any, TypedDict, Unpack

from fastapi import APIRouter as FastAPIRouter
from fastapi import WebSocket as FastAPIWebSocket
from fastapi.params import Depends
from fastapi.routing import iter_route_contexts
from fastapi.sse import EventSourceResponse
from starlette.routing import BaseRoute, WebSocketRoute

from fastapi_canon.errors import ConfigurationError, ResponseConfigurationError
from fastapi_canon.routing.gates import (
    Requirements,
    admission_dependency,
    admission_requirements,
    gate_requirements,
)
from fastapi_canon.routing.http import APIRouteOptions as APIRouteOptions
from fastapi_canon.routing.http import CanonRouter, RouteDependency
from fastapi_canon.routing.http import IncludeRouterOptions as IncludeRouterOptions
from fastapi_canon.routing.http import RouteOptions as RouteOptions
from fastapi_canon.routing.http import RouterOptions as RouterOptions
from fastapi_canon.routing.injected_route import InjectedRoute, inject_endpoint
from fastapi_canon.routing.traversal import iter_contract_routes

if TYPE_CHECKING:
    from fastapi_canon.error import AnyError
    from fastapi_canon.response import CanonResponse
    from fastapi_canon.websockets import (
        Limits,
        MessageType,
        RpcDrain,
        RpcMiddlewareLike,
        RpcRejectionDeclaration,
        RpcRejections,
        SocketProtocol,
        WebSocket,
    )


class WebSocketOptions(TypedDict, total=False):
    version: int
    context: Callable[..., Awaitable[Any]] | None
    rejects: Sequence[RpcRejectionDeclaration]
    rejections: RpcRejections | None
    middleware: Sequence[RpcMiddlewareLike]
    limits: Limits | None
    drain: RpcDrain | None


class Router(CanonRouter):
    def __init__(
        self,
        *,
        include: Sequence[FastAPIRouter] = (),
        **kwargs: Unpack[RouterOptions],
    ) -> None:
        kwargs.setdefault("route_class", InjectedRoute)
        super().__init__(**kwargs)
        if self.gate_dependencies:
            self.dependencies.insert(0, admission_dependency(self.raises))
        if include:
            self.include_routers(*include)

    @property
    def routes(self) -> list[BaseRoute]:
        if self.gate_dependencies:
            for route in iter_route_contexts(self._routes):
                dependencies = getattr(route, "dependencies", ())
                if isinstance(route.original_route, WebSocketRoute):
                    self._check_websocket_route(
                        route.original_route.path, route.original_route.endpoint
                    )
                if not all(dep in dependencies for dep in self.gate_dependencies):
                    raise ConfigurationError(
                        f"Route {route.path!r} cannot inherit HTTP gates. "
                        "Register a FastAPI operation on the protected router."
                    )
        return self._routes

    @routes.setter
    def routes(self, routes: list[BaseRoute]) -> None:
        self._routes = routes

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

    def include_routers(
        self, *routers: FastAPIRouter, **options: Unpack[IncludeRouterOptions]
    ) -> None:
        for router in routers:
            self.include_router(router, **options)

    def include_websocket(self, endpoint: WebSocket) -> None:
        from fastapi_canon.websockets.adapters.mount import mount_websocket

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
        from fastapi_canon.websockets import WebSocketNamespace
        from fastapi_canon.websockets.adapters.fastapi import (
            CanonWebSocketRouter,
        )
        from fastapi_canon.websockets.adapters.mount import mount_adapter

        gates = admission_requirements(
            requires, path=self.prefix + path, inherited=self.raises, raises=raises
        )
        connection = _connection_options(options, gates.raises)

        def decorate(stream: Stream) -> Stream:
            namespace = WebSocketNamespace(self.namespace or "")
            declare: Any = namespace.stream(
                content_type=content_type,
                input_content_type=input_content_type,
                summary=summary,
            )
            declare(stream)
            adapter = CanonWebSocketRouter(prefix=self.prefix, **connection)
            adapter.stream(
                path,
                stream,
                name=self._endpoint_name(path, name),
                subprotocol=subprotocol,
            )
            self._included_error_registries.extend(
                mount_adapter(
                    self,
                    adapter,
                    path=path,
                    dependencies=dependencies,
                    gates=gates.dependencies,
                    default_name=name is None,
                )
            )
            return stream

        return decorate

    def socket[Handler: Callable[..., Any]](
        self,
        path: str,
        *,
        protocol: SocketProtocol | None = None,
        messages: Sequence[MessageType] | None = None,
        closes: Sequence[RpcRejectionDeclaration] = (),
        summary: str | None = None,
        name: str | None = None,
        dependencies: Sequence[Depends] = (),
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        subprotocol: str | None = None,
        **options: Unpack[WebSocketOptions],
    ) -> Callable[[Handler], Handler]:
        from fastapi_canon.websockets import WebSocketNamespace
        from fastapi_canon.websockets.adapters.fastapi import (
            CanonWebSocketRouter,
        )
        from fastapi_canon.websockets.adapters.mount import mount_adapter
        from fastapi_canon.websockets.namespace import declare_socket

        gates = admission_requirements(
            requires, path=self.prefix + path, inherited=self.raises, raises=raises
        )
        connection = _connection_options(options, gates.raises)

        def decorate(handler: Handler) -> Handler:
            namespace = WebSocketNamespace(self.namespace or "")
            declare_socket(
                namespace,
                handler,
                protocol=protocol,
                messages=messages,
                closes=closes,
                summary=summary,
            )
            adapter = CanonWebSocketRouter(prefix=self.prefix, **connection)
            adapter.socket(
                path,
                handler,
                name=self._endpoint_name(path, name),
                subprotocol=subprotocol,
            )
            self._included_error_registries.extend(
                mount_adapter(
                    self,
                    adapter,
                    path=path,
                    dependencies=dependencies,
                    gates=gates.dependencies,
                    default_name=name is None,
                )
            )
            return handler

        return decorate

    def api_route[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[AnyError] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        response: CanonResponse | None = None,
        **kwargs: Unpack[APIRouteOptions],
    ) -> Callable[[CallableT], CallableT]:
        response_class = kwargs.get("response_class")
        if not (
            isinstance(response_class, type)
            and issubclass(response_class, EventSourceResponse)
        ):
            return super().api_route(
                path,
                raises=raises,
                http_statuses=http_statuses,
                response=response,
                requires=requires,
                **kwargs,
            )
        if response is not None:
            raise ResponseConfigurationError(
                f"stream {path!r} infers its event contract; remove response="
            )
        return self._stream(
            path,
            raises=raises,
            requires=requires,
            http_statuses=http_statuses,
            options=kwargs,
        )

    def _stream[Endpoint: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[AnyError],
        http_statuses: Sequence[int],
        requires: Requirements,
        options: APIRouteOptions,
    ) -> Callable[[Endpoint], Endpoint]:
        from fastapi_canon.sse.canon import CanonStreamRouter

        gates = gate_requirements(requires, path=self.prefix + path)
        adapter = CanonStreamRouter(
            dependencies=gates.dependencies,
            namespace=self.namespace,
            generate_unique_id_function=self.generate_unique_id_function,
            raises=tuple(dict.fromkeys((*self.raises, *gates.raises))),
            http_statuses=self.http_statuses,
        )
        register = adapter.stream(
            path,
            raises=raises,
            http_statuses=http_statuses,
            **options,
        )

        def decorate(endpoint: Endpoint) -> Endpoint:
            if issubclass(self.route_class, InjectedRoute):
                register(inject_endpoint(endpoint))
            else:
                register(endpoint)
            self.include_router(adapter)
            return endpoint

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

    def _endpoint_name(self, path: str, name: str | None) -> str:
        from fastapi_canon.websockets.definition import (
            endpoint_name_for_path,
        )

        return name if name is not None else endpoint_name_for_path(self.prefix + path)


def _connection_options(
    options: WebSocketOptions, raises: Sequence[AnyError]
) -> WebSocketOptions:
    unknown = options.keys() - WebSocketOptions.__optional_keys__
    if unknown:
        raise TypeError(f"Unexpected WebSocket option {min(unknown)!r}")
    return {**options, "rejects": (*options.get("rejects", ()), *raises)}


def _websocket_path(path: str) -> str:
    return re.sub(r"\{[^}:]+(?=[:}])", "{parameter", path)
