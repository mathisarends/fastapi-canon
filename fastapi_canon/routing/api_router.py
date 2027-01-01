from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Unpack

from fastapi import APIRouter as FastAPIRouter
from fastapi.routing import iter_route_contexts
from fastapi.sse import EventSourceResponse
from starlette.routing import BaseRoute, WebSocketRoute

from fastapi_canon.errors import ConfigurationError

from .declarations import normalize_raises
from .gates import (
    Requirements,
    admission_dependency,
    gate_requirements,
)
from .http import (
    HttpRouterKwargs,
    NativeAPIRouteKwargs,
    RouteDependency,
    RouteOptions,
    distinct_errors,
)
from .injected_route import InjectedRoute, inject_endpoint
from .webrtc_router import WebRTCRouter

if TYPE_CHECKING:
    from fastapi_canon.error import ErrorDeclaration
    from fastapi_canon.response import CanonResponse
    from fastapi_canon.websockets.websocket import WebSocket


def _children(routers: Sequence[FastAPIRouter]) -> Sequence[FastAPIRouter]:
    values: object = routers
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        raise ConfigurationError("include must be a sequence of APIRouter instances")
    return routers


class _SseKwargs(RouteOptions[RouteDependency], total=False):
    raises: Sequence[ErrorDeclaration]
    http_statuses: Sequence[int]
    requires: Requirements
    response_class: type[EventSourceResponse]


class SseRoutes:
    def __init__(self, router: Router) -> None:
        self._router = router

    def get[CallableT: Callable[..., Any]](
        self, path: str, **kwargs: Unpack[_SseKwargs]
    ) -> Callable[[CallableT], CallableT]:
        return self.api_route(path, methods=["GET"], **kwargs)

    def post[CallableT: Callable[..., Any]](
        self, path: str, **kwargs: Unpack[_SseKwargs]
    ) -> Callable[[CallableT], CallableT]:
        return self.api_route(path, methods=["POST"], **kwargs)

    def api_route[CallableT: Callable[..., Any]](
        self, path: str, *, methods: list[str], **kwargs: Unpack[_SseKwargs]
    ) -> Callable[[CallableT], CallableT]:
        return self._router._sse_route(path, methods=methods, **kwargs)


class Router(WebRTCRouter):
    def __init__(
        self,
        *,
        include: Sequence[FastAPIRouter] = (),
        websocket: WebSocket | None = None,
        **kwargs: Unpack[HttpRouterKwargs],
    ) -> None:
        kwargs.setdefault("route_class", InjectedRoute)
        super().__init__(websocket=websocket, **kwargs)
        if self.gate_dependencies or self.declared_raises:
            self.dependencies.insert(
                0,
                admission_dependency(
                    self.raises, operation_errors=self.declared_raises
                ),
            )
        for router in _children(include):
            self.include_router(router)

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

    @property
    def sse(self) -> SseRoutes:
        return SseRoutes(self)

    def api_route[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        idempotent: bool = False,
        response: CanonResponse | None = None,
        **kwargs: Unpack[NativeAPIRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        response_class = kwargs.get("response_class")
        if isinstance(response_class, type) and issubclass(
            response_class, EventSourceResponse
        ):
            raise ConfigurationError(
                "Declare event streams with @router.sse.get(), @router.sse.post() "
                "or @router.sse.api_route() instead of "
                "response_class=EventSourceResponse"
            )
        return super().api_route(
            path,
            raises=raises,
            http_statuses=http_statuses,
            response=response,
            idempotent=idempotent,
            requires=requires,
            **kwargs,
        )

    def _sse_route[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        **kwargs: Unpack[NativeAPIRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        from fastapi_canon.sse.streams import stream_endpoint, stream_operations  # noqa: PLC0415 -- load the transport only when used

        local = normalize_raises(raises, parameter="raises")
        gates = gate_requirements(requires, path=self.prefix + path)
        errors = distinct_errors((*self.raises, *gates.raises, *local))
        operations = stream_operations(
            kwargs,
            errors,
            generate_id=self._operation_id_generator(
                kwargs.get("generate_unique_id_function")
            ),
        )
        self._register_errors(errors)
        registry = self.error_registry

        def decorate(endpoint: CallableT) -> CallableT:
            streamed, profile = stream_endpoint(endpoint, registry, errors)
            if issubclass(self.route_class, InjectedRoute):
                streamed = inject_endpoint(streamed)
            if profile == "resume" and any(
                op.get("methods") != ["GET"] for op in operations
            ):
                raise ConfigurationError("Resumable SSE streams require GET")
            for operation in operations:
                if profile:
                    extra = dict(operation.get("openapi_extra") or {})
                    extra["x-canon-stream"] = {
                        **extra["x-canon-stream"],
                        profile: True,
                    }
                    operation = {**operation, "openapi_extra": extra}
                super(Router, self).api_route(
                    path,
                    raises=local,
                    http_statuses=http_statuses,
                    requires=requires,
                    **operation,
                )(streamed)
            return endpoint

        return decorate
