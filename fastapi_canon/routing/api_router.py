from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any, TypedDict, Unpack

from fastapi import APIRouter as FastAPIRouter
from fastapi import WebSocket
from fastapi.params import Depends
from fastapi.routing import APIWebSocketRoute, iter_route_contexts
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, create_model
from pydantic.fields import FieldInfo
from starlette.requests import HTTPConnection
from starlette.routing import BaseRoute, WebSocketRoute

from fastapi_canon.error.contributions import error_registries
from fastapi_canon.errors import ConfigurationError, ResponseConfigurationError
from fastapi_canon.routing.declarations import normalize_raises
from fastapi_canon.routing.gates import (
    AdmissionDependency,
    GateRequirements,
    Requirements,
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
        RpcProtocol,
        RpcRejectionDeclaration,
        RpcRejections,
        SocketProtocol,
        WebSocketChannel,
    )


class ChannelOptions(TypedDict, total=False):
    version: int
    context: Callable[..., Awaitable[Any]] | None
    rejects: Sequence[RpcRejectionDeclaration]
    rejections: RpcRejections | None
    middleware: Sequence[RpcMiddlewareLike]
    limits: Limits | None
    drain: RpcDrain | None


class APIRouter(CanonRouter):
    def __init__(
        self,
        *,
        include: Sequence[FastAPIRouter] = (),
        **kwargs: Unpack[RouterOptions],
    ) -> None:
        kwargs.setdefault("route_class", InjectedRoute)
        super().__init__(**kwargs)
        if self.gate_dependencies:
            self.dependencies.insert(0, _admission_dependency(self.raises))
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
        endpoint: Callable[[WebSocket], Awaitable[None]],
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

    def include_channel(
        self,
        channel: WebSocketChannel,
        *,
        path: str,
        name: str | None = None,
        dependencies: Sequence[Depends] = (),
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        subprotocol: str | None = None,
        summary: str | None = None,
        **options: Unpack[ChannelOptions],
    ) -> None:
        self.include_channels(
            channel,
            path=path,
            name=name,
            dependencies=dependencies,
            requires=requires,
            raises=raises,
            subprotocol=subprotocol,
            summary=summary,
            **options,
        )

    def include_channels(
        self,
        first: WebSocketChannel,
        /,
        *others: WebSocketChannel,
        path: str,
        name: str | None = None,
        dependencies: Sequence[Depends] = (),
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        subprotocol: str | None = None,
        summary: str | None = None,
        **options: Unpack[ChannelOptions],
    ) -> None:
        from fastapi_canon.websockets import WebSocketChannel
        from fastapi_canon.websockets.adapters.fastapi import (
            CanonWebSocketRouter,
        )

        channels = (first, *others)
        snapshot = WebSocketChannel()
        for channel in channels:
            if not isinstance(channel, WebSocketChannel):
                raise ConfigurationError("include_channel expects a WebSocketChannel")
            snapshot.include_channel(channel)
        protocol = snapshot.freeze()
        if protocol.streams or protocol.sockets:
            raise ConfigurationError(
                "include_channel accepts JSON-RPC methods and message streams; "
                "declare binary streams with @router.stream and sockets with @router.socket"
            )
        gates = self._admission_requirements(path, requires, raises)
        connection = _connection_options(options, gates.raises)
        adapter = CanonWebSocketRouter(prefix=self.prefix, **connection)
        adapter.socket(
            path,
            channels=[snapshot],
            name=self._endpoint_name(path, name),
            path_model=_channel_path_model(protocol),
            subprotocol=subprotocol,
            summary=summary,
        )
        self._include_websocket_adapter(
            adapter,
            path,
            dependencies,
            gates=gates.dependencies,
            default_name=name is None,
            source_channels=channels,
        )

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
        **options: Unpack[ChannelOptions],
    ) -> Callable[[Stream], Stream]:
        from fastapi_canon.websockets import WebSocketChannel
        from fastapi_canon.websockets.adapters.fastapi import (
            CanonWebSocketRouter,
        )

        gates = self._admission_requirements(path, requires, raises)
        connection = _connection_options(options, gates.raises)

        def decorate(stream: Stream) -> Stream:
            channel = WebSocketChannel(namespace=self.namespace or "")
            declare: Any = channel.stream(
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
            self._include_websocket_adapter(
                adapter,
                path,
                dependencies,
                gates=gates.dependencies,
                default_name=name is None,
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
        **options: Unpack[ChannelOptions],
    ) -> Callable[[Handler], Handler]:
        from fastapi_canon.websockets import WebSocketChannel
        from fastapi_canon.websockets.adapters.fastapi import (
            CanonWebSocketRouter,
        )
        from fastapi_canon.websockets.channel import declare_socket

        gates = self._admission_requirements(path, requires, raises)
        connection = _connection_options(options, gates.raises)

        def decorate(handler: Handler) -> Handler:
            channel = WebSocketChannel(namespace=self.namespace or "")
            declare_socket(
                channel,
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
            self._include_websocket_adapter(
                adapter,
                path,
                dependencies,
                gates=gates.dependencies,
                default_name=name is None,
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

    def _admission_requirements(
        self, path: str, requires: Requirements, raises: Sequence[AnyError]
    ) -> GateRequirements:
        gates = gate_requirements(requires, path=self.prefix + path)
        local = normalize_raises(raises, parameter="raises")
        errors = (*self.raises, *gates.raises, *local)
        if not errors:
            return gates
        admission = _admission_dependency(
            errors, prepare_gates=bool(gates.dependencies)
        )
        return GateRequirements(
            dependencies=(admission, *gates.dependencies),
            raises=tuple(dict.fromkeys(errors)),
        )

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
            channel_name_for_path,
        )

        return name if name is not None else channel_name_for_path(self.prefix + path)

    def _include_websocket_adapter(
        self,
        adapter: Any,
        path: str,
        dependencies: Sequence[Depends],
        *,
        gates: Sequence[Depends],
        default_name: bool,
        source_channels: tuple[WebSocketChannel, ...] = (),
    ) -> None:
        from fastapi_canon.websockets.definition import (
            DEFAULT_ENDPOINT_NAME_ATTRIBUTE,
            SOURCE_CHANNEL_ATTRIBUTE,
        )

        adapter.freeze()
        route = adapter.routes[0]
        if not isinstance(route, APIWebSocketRoute):
            raise ConfigurationError("The channel adapter did not produce a WebSocket")
        if default_name:
            route.endpoint.__dict__[DEFAULT_ENDPOINT_NAME_ATTRIBUTE] = True
        if source_channels:
            route.endpoint.__dict__[SOURCE_CHANNEL_ATTRIBUTE] = source_channels
        self.add_api_websocket_route(
            path,
            route.endpoint,
            name=route.name,
            dependencies=[*route.dependencies, *gates, *dependencies]
            if gates
            else [*dependencies, *route.dependencies],
        )
        self._included_error_registries.extend(error_registries(adapter))


def _connection_options(
    options: ChannelOptions, raises: Sequence[AnyError]
) -> ChannelOptions:
    unknown = options.keys() - ChannelOptions.__optional_keys__
    if unknown:
        raise TypeError(f"Unexpected WebSocket option {min(unknown)!r}")
    return {**options, "rejects": (*options.get("rejects", ()), *raises)}


def _admission_dependency(
    errors: Sequence[AnyError], *, prepare_gates: bool = True
) -> AdmissionDependency:
    async def prepare(connection: HTTPConnection) -> AsyncGenerator[None]:
        if not prepare_gates or not isinstance(connection, WebSocket):
            yield
            return
        admit = connection.scope["endpoint"].__canon_admission__
        async with admit(connection, errors):
            yield

    return AdmissionDependency(prepare, errors=tuple(errors))


def _channel_path_model(protocol: RpcProtocol) -> type[BaseModel] | None:
    from fastapi_canon.websockets.protocol import (
        ChannelPathParams,
        path_input_names,
    )

    fields: dict[str, FieldInfo] = {}
    owners: dict[str, str] = {}
    inputs: dict[str, tuple[FieldInfo, str]] = {}
    operations: list[tuple[str, type[BaseModel] | None]] = [
        *((method.name, method.path_model) for method in protocol.methods),
        *((stream.name, stream.path_model) for stream in protocol.subscriptions),
    ]
    for operation, path_model in operations:
        if path_model is None:
            continue
        for field_name, field in path_model.model_fields.items():
            previous = fields.setdefault(field_name, field)
            previous_alias = previous.validation_alias
            alias = field.validation_alias
            previous_input = field_name if previous_alias is None else previous_alias
            field_input = field_name if alias is None else alias
            if previous_input != field_input:
                first, second = sorted((owners[field_name], operation))
                msg = (
                    f"RPC operations {first} and {second} declare path parameter "
                    f"{field_name!r} with different input aliases"
                )
                raise ConfigurationError(msg)
            owners.setdefault(field_name, operation)
            for input_name in path_input_names(field_name, field):
                other, owner = inputs.setdefault(input_name, (field, operation))
                if other.annotation != field.annotation:
                    difference = "types"
                elif other.metadata != field.metadata:
                    difference = "constraints"
                else:
                    continue
                msg = (
                    f"RPC operations {owner} and {operation} declare path "
                    f"parameter {input_name!r} with different {difference}"
                )
                raise ConfigurationError(msg)
    if not fields:
        return None
    definitions: dict[str, Any] = {
        name: (field.annotation, field) for name, field in fields.items()
    }
    model: type[BaseModel] = create_model(
        "ChannelPathParams", __base__=ChannelPathParams, **definitions
    )
    return model


def _websocket_path(path: str) -> str:
    return re.sub(r"\{[^}:]+(?=[:}])", "{parameter", path)
