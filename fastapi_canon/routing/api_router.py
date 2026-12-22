from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Unpack

from fastapi import APIRouter as FastAPIRouter
from fastapi.routing import iter_route_contexts
from fastapi.sse import EventSourceResponse
from starlette.routing import BaseRoute, WebSocketRoute

from fastapi_canon.errors import ConfigurationError, ResponseConfigurationError

from .gates import (
    Requirements,
    admission_dependency,
    gate_requirements,
)
from .http import APIRouteOptions as APIRouteOptions
from .http import IncludeRouterOptions as IncludeRouterOptions
from .http import RouteOptions as RouteOptions
from .http import RouterOptions as RouterOptions
from .injected_route import InjectedRoute, inject_endpoint
from .websocket_router import WebSocketOptions as WebSocketOptions
from .websocket_router import WebSocketRouter

if TYPE_CHECKING:
    from fastapi_canon.error import AnyError
    from fastapi_canon.response import CanonResponse


class Router(WebSocketRouter):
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

    def include_routers(
        self, *routers: FastAPIRouter, **options: Unpack[IncludeRouterOptions]
    ) -> None:
        for router in routers:
            self.include_router(router, **options)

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
